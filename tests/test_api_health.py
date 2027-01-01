"""Tests for api.routes.health — /health and /ready."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tests.conftest import build_test_app


def test_health_always_200(api_client: TestClient) -> None:
    r = api_client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_ready_after_state_set(api_client: TestClient) -> None:
    """build_test_app populates state.ready=True, so /ready should be ready."""
    r = api_client.get("/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    # 3 courses seeded, BM25 corpus over the same 3
    assert body["courses_indexed"] == 3
    assert body["bm25_corpus"] == 3


def test_ready_warming_when_state_missing(empty_db: sqlite3.Connection) -> None:
    """Bare app with no state populated → /ready returns 'warming'."""
    from api.main import create_app  # noqa: PLC0415

    app = create_app(run_startup=False)
    # Don't populate state; mimic a process that's still in lifespan.
    with TestClient(app) as client:
        r = client.get("/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "warming"
    assert r.json()["courses_indexed"] == 0
    assert r.json()["bm25_corpus"] == 0


@pytest.mark.parametrize(
    ("component", "value"),
    [
        ("ready", False),
        ("embedder", None),
        ("faiss_index", None),
        ("bm25_corpus", None),
        ("faiss_index", SimpleNamespace(count=0)),
        ("bm25_corpus", SimpleNamespace(count=0)),
    ],
)
def test_ready_rejects_incomplete_state(
    api_client: TestClient, component: str, value: object,
) -> None:
    """A live process with an incomplete retrieval stack is not ready."""
    setattr(api_client.app.state, component, value)
    response = api_client.get("/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "warming"
    assert api_client.get("/health").status_code == 200


def test_ready_allows_optional_reranker_degraded_mode(api_client: TestClient) -> None:
    api_client.app.state.reranker = None
    response = api_client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_ready_documents_unavailable_response(api_client: TestClient) -> None:
    responses = api_client.get("/openapi.json").json()["paths"]["/ready"]["get"]["responses"]
    assert "503" in responses


def test_request_id_header_round_trip(api_client: TestClient) -> None:
    """RequestLogMiddleware echoes (or assigns) x-request-id."""
    r = api_client.get("/health", headers={"x-request-id": "test-abc-123"})
    assert r.headers["x-request-id"] == "test-abc-123"

    r2 = api_client.get("/health")  # no incoming id → server assigns one
    assert r2.headers.get("x-request-id")
    assert len(r2.headers["x-request-id"]) >= 8


def test_build_test_app_helper_exposed() -> None:
    """The conftest helper is part of the test fixture contract — keep it
    importable so dedicated tests can build apps with non-default state."""
    assert callable(build_test_app)


@pytest.fixture
def startup(monkeypatch, tmp_path, empty_db):
    from api import main  # noqa: PLC0415
    from rag import onnx_backend, openvino_backend  # noqa: PLC0415

    app = main.create_app()
    index = build_test_app(empty_db).state.faiss_index
    index.save(tmp_path, model_name="test/encoder", atomic=False)
    warnings = []
    log = SimpleNamespace(info=lambda *a, **kw: None,
                          warning=lambda event, **kw: warnings.append(event))
    monkeypatch.setattr(main, "configure_logging", lambda: log)
    monkeypatch.setattr(main, "connect", lambda path: empty_db)
    settings = main.settings.model_copy(update=dict(
        enable_reranker=True, embedding_device="cpu", enable_torch_compile=False,
        faiss_index_path=str(tmp_path), embedding_model="test/encoder",
        openvino_device="CPU", openvino_cache_dir=str(tmp_path / "cache"),
        reranker_max_length=192, onnx_providers=" CUDAExecutionProvider, CPUExecutionProvider ",
        openvino_model_dir=None, onnx_model_dir=None, query_log_retention_days=0,
    ))
    monkeypatch.setattr(main, "settings", settings)

    class Model:
        def __init__(self, path=None, **options):
            self.path, self.options, self.warm = path, options, 0

        @classmethod
        def from_path(cls, path, **options):
            if cls is Ranker and not settings.enable_reranker:
                pytest.fail("disabled reranker loaded")
            return cls(path, **options)

        def heat(self, texts):
            assert not getattr(app.state, "ready", False)
            self.warm += bool(texts and texts[0])

    class Encoder(Model):
        encode = Model.heat

    class Ranker(Model):
        def score(self, query, texts):
            assert query
            self.heat(texts)

    monkeypatch.setattr(main, "BGEM3Embedder", Encoder)
    monkeypatch.setattr(main, "CrossEncoderReranker", Ranker)
    monkeypatch.setattr(openvino_backend, "OvEmbedder", Encoder)
    monkeypatch.setattr(openvino_backend, "OvReranker", Ranker)
    monkeypatch.setattr(onnx_backend, "OnnxEmbedder", Encoder)
    monkeypatch.setattr(onnx_backend, "OnnxReranker", Ranker)
    monkeypatch.setattr(onnx_backend, "default_providers", lambda: ["CPUExecutionProvider"])
    return app, settings, warnings


def _export(settings, root, backend, omit):
    settings.inference_backend = backend
    if backend == "pytorch" or omit == "unset":
        return
    setattr(settings, backend + "_model_dir", str(root))
    for role in ("embedder", "reranker"):
        (root / role).mkdir()
        if role != omit:
            name = "openvino_model.xml" if backend == "openvino" else "model.onnx"
            (root / role / name).touch()


@pytest.mark.parametrize("backend", ["openvino", "onnx"])
@pytest.mark.parametrize("missing", ["unset", "embedder", "reranker"])
def test_startup_identifies_missing_models_before_serving(startup, tmp_path, backend, missing):
    app, settings, _ = startup
    _export(settings, tmp_path, backend, missing)
    filename = "openvino_model.xml" if backend == "openvino" else "model.onnx"
    expected = backend.upper() + "_MODEL_DIR" if missing == "unset" else missing + ".*" + filename
    with pytest.raises(RuntimeError, match=expected), TestClient(app):
        pytest.fail("startup succeeded")
    assert not getattr(app.state, "ready", False)


@pytest.mark.parametrize("backend", ["openvino", "onnx", "pytorch"])
@pytest.mark.parametrize("enabled", [True, False])
def test_ready_serves_the_configured_warm_models(startup, tmp_path, backend, enabled):
    app, settings, warnings = startup
    # Serve a legacy manifest with no runtime metadata.
    # 中文：旧清单缺少计算环境信息，仍须正常启动。
    path = tmp_path / "index_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for field in ("embedding_backend", "embedding_device", "embedding_precision"):
        manifest.pop(field, None)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    settings.enable_reranker = enabled
    _export(settings, tmp_path, backend, None if enabled else "reranker")
    if not enabled:
        settings.onnx_providers = "auto"
    with TestClient(app) as client:
        assert client.get("/ready").status_code == 200
        assert "api.startup.faiss_manifest_missing" not in warnings
        for role in ("embedder", "reranker"):
            model = getattr(app.state, role)
            if role == "reranker" and not enabled:
                assert model is None
                continue
            assert model.warm == 1
            if backend == "pytorch":
                assert model.path is None
                if role == "embedder":
                    assert model.options.get("model_name") == settings.embedding_model
                continue
            folder = tmp_path / role
            if role == "embedder":
                assert model.options["tokenizer_id"] == "test/encoder"
            if backend == "openvino":
                assert model.path == str(folder)
                assert model.options["device"] == "CPU"
                assert model.options["cache_dir"] == str(tmp_path / "cache")
                if role == "reranker":
                    assert model.options["max_length"] == 192
            else:
                assert model.path == str(folder / "model.onnx")
                providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
                assert model.options["providers"] == (providers if enabled else providers[1:])


@pytest.mark.parametrize(("remove", "add"), [(1, 1), (0, 4), (1, 0), (0, 0)])
def test_startup_compares_course_ids_once_without_changing_ready(startup, empty_db, remove, add):
    from api import main

    app, settings, _ = startup
    settings.inference_backend = "pytorch"
    errors = []
    main.configure_logging().error = lambda event, **kw: errors.append((event, kw))
    if remove:
        empty_db.execute("UPDATE courses SET status='pending' WHERE course_id='c-aai-6600'")
    empty_db.executemany(
        "INSERT INTO courses (course_id, primary_code, primary_name, metadata, generated_json,"
        " raw_text, status) VALUES (?, ?, 'Test', '{}', '{}', 'extra course', 'indexed')",
        [(f"extra-{i}", f"CS {1010 + i}") for i in range(add)],
    )
    with TestClient(app) as client:
        for _ in range(2):
            response = client.get("/ready")
            assert response.status_code == 200
            assert response.json() == {
                "status": "ready", "courses_indexed": 3, "bm25_corpus": 3 - remove + add,
            }
    if remove or add:
        assert errors == [("api.startup.course_id_mismatch", {
            "index_only": remove, "db_only": add,
            "index_only_sample": ["c-aai-6600"] if remove else [],
            "db_only_sample": [f"extra-{i}" for i in range(min(3, add))],
        })]
    else:
        assert not errors


def test_startup_with_empty_index_stays_warming_without_mismatch(startup, tmp_path):
    from api import main

    app, settings, _ = startup
    settings.inference_backend = "pytorch"
    errors = []
    main.configure_logging().error = lambda event, **kw: errors.append(event)
    main.FaissIndex().save(tmp_path, model_name=settings.embedding_model, atomic=False)
    with TestClient(app) as client:
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json() == {"status": "warming", "courses_indexed": 0, "bm25_corpus": 3}
    assert not errors


def test_an_index_without_a_manifest_warns_but_still_serves(startup, tmp_path):
    app, settings, warnings = startup
    _export(settings, tmp_path, "openvino", None)
    (tmp_path / "index_manifest.json").unlink()
    with TestClient(app) as client:
        assert client.get("/ready").status_code == 200
        assert "api.startup.faiss_manifest_missing" in warnings


@pytest.mark.parametrize("step", ["from_path", "score"])
def test_a_reranker_that_cannot_load_or_warm_up_stops_startup(
        startup, tmp_path, monkeypatch, step):
    from rag.openvino_backend import OvReranker  # noqa: PLC0415

    def fail(*args, **options):
        raise RuntimeError("compile failed")

    app, settings, _ = startup
    _export(settings, tmp_path, "openvino", None)
    monkeypatch.setattr(OvReranker, step, fail)
    with pytest.raises(RuntimeError, match="compile failed"), TestClient(app):
        pytest.fail("startup succeeded")
    assert not getattr(app.state, "ready", False)
