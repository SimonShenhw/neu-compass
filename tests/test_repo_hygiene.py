"""The repository is public: its tracked text files name no address on a private network and no one's home directory.

An evaluation run over the home network, a log pasted from WSL or a note on a deploy can carry an address on a private
network (RFC 1918, the shared space of RFC 6598 that Tailscale hands out, link-local, an IPv6 unique local address) or
a path under someone's home directory (Windows, WSL, Linux, macOS). Every tracked file is read, and every file that is
not binary is searched for either, its path included. Placeholders do not count: a user name written `<you>`, `*`,
`$USER`, `%USERNAME%` or `...`, and the shared `Public` and `Default` profiles. Lock files are generated from package
registries and are left out (their four-part version numbers read as addresses); the few strings that look like
either but are neither are listed in ALLOWED with their reasons, and an entry no file needs any more fails too.

A host name or an account can be checked as well without writing it here: list them in REPO_HYGIENE_PRIVATE_WORDS,
separated by commas or spaces. Each counts as a whole word in any case, and a failure names the file and line, not the
word. Unset, that check has nothing to look for.

中文：仓库是公开的，跟踪的文本文件里不能有内网地址（RFC 1918、Tailscale 用的 RFC 6598 共享地址段、链路本地、IPv6
唯一本地地址），也不能有某个人的用户目录（Windows、WSL、Linux、macOS）。逐个读跟踪的文件，不是二进制的都查，路径
本身也查。占位写法不算：`<you>`、`*`、`$USER`、`%USERNAME%`、`...`，以及公用的 Public、Default。锁文件由包仓库
生成，不查（四段的版本号像地址）；像地址或用户目录、其实都不是的少数几处列在 ALLOWED 里并写明原因，哪一条已经
用不上了也算失败。主机名、账号名不写进这里：放进环境变量 REPO_HYGIENE_PRIVATE_WORDS（逗号或空格隔开），按整词、
不分大小写查，失败时只报文件和行号，不报是哪个词；不设就不查这一项。
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PRIVATE_WORDS_ENV = "REPO_HYGIENE_PRIVATE_WORDS"

# Generated from package registries and never edited by hand; their version numbers read as addresses.
# 中文：由包仓库生成、不手改的锁文件；里面的版本号像地址。
GENERATED = frozenset(
    {
        "uv.lock",
        "web/package-lock.json",
        "web/tools/e2e/package-lock.json",
        "web/tools/openapi-types/package-lock.json",
    }
)

# (path, what matched): looks like an address or a home directory and is neither. Each match is built at run time,
# as the cases below are, so this file does not match itself. 中文：（路径, 匹配到的文字）：看着像地址或用户目录，
# 其实都不是。匹配文字在运行时拼出来（和下面的用例一样），免得本文件自己被查出来。
ALLOWED = {
    ("scripts/bench_path.py", "/home/" + "x"): "a made-up path in an example of --paths",
}

# Not inside a longer number or a word (v10.1.2.3, a fifth part), but after or before `_` (run_<address>.json).
# 中文：不算更长数字或单词里的一段（v10.1.2.3、第五段），但前后是下划线的算（run_<地址>.json）。
PRIVATE_IPV4 = re.compile(
    r"(?<![A-Za-z0-9.])"
    r"(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])|169\.254)"
    r"\.\d{1,3}\.\d{1,3}"
    r"(?![A-Za-z0-9]|\.\d)"
)
UNIQUE_LOCAL_IPV6 = re.compile(r"(?i)(?<![\w:])f[cd][0-9a-f]{2}(?::[0-9a-f]{0,4}){2,7}(?![\w:])")
_NAME = r"[^\\/\s\"'`<>*%$|{}()\[\],;]+"
HOME_DIR = re.compile(
    rf"(?:(?i:\b[a-z]:|/mnt/[a-z])[\\/]+(?i:users)[\\/]+(?P<windows>{_NAME})"
    rf"|(?i:\\\\wsl(?:\$|\.localhost)\\[^\\\s]+)\\home\\(?P<unc>{_NAME})"
    rf"|(?<![\w.~-])/home/(?P<linux>{_NAME})"
    rf"|(?<![\w.:~-])/Users/(?P<mac>{_NAME}))"
)
SHARED_PROFILES = frozenset({"public", "default"})


def findings(text: str, private_words: tuple[str, ...] = ()) -> list[tuple[int, str, str]]:
    """(line, kind, what to show) for each address on a private network, home directory and private word in text.

    中文：文本里每个内网地址、用户目录和私有词：（行号, 类别, 显示的文字）。私有词不显示原词。
    """
    found = []
    words = [
        re.compile(rf"(?i)(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])")
        for word in private_words
        if word
    ]
    for number, line in enumerate(text.split("\n"), 1):
        found += [
            (number, "private address", match.group(0)) for match in PRIVATE_IPV4.finditer(line)
        ]
        found += [
            (number, "private address", match.group(0))
            for match in UNIQUE_LOCAL_IPV6.finditer(line)
        ]
        for match in HOME_DIR.finditer(line):
            name = next(group for group in match.groups() if group is not None)
            if name.strip(".") and name.lower() not in SHARED_PROFILES:
                found.append((number, "home directory", match.group(0)))
        found += [
            (number, "private word", f"#{index + 1} of {PRIVATE_WORDS_ENV}")
            for index, word in enumerate(words)
            if word.search(line)
        ]
    return found


def private_words() -> tuple[str, ...]:
    return tuple(
        word for word in re.split(r"[,\s]+", os.environ.get(PRIVATE_WORDS_ENV, "")) if word
    )


def tracked_texts(root: Path = ROOT) -> dict[str, str]:
    """Every tracked file but the lock files, by path: binary files (a NUL byte) are left out.

    中文：除锁文件外每个跟踪的文件，按路径；二进制文件（含 NUL 字节）不算。
    """
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
    ).stdout
    texts = {}
    for path in listing.decode("utf-8").split("\0"):
        file = root / path
        if not path or path in GENERATED or not file.is_file():
            continue
        data = file.read_bytes()
        if b"\0" not in data:
            texts[path] = data.decode("utf-8", errors="replace")
    return texts


def file_findings(path: str, text: str, words: tuple[str, ...]) -> list[tuple[int, str, str]]:
    """A file's findings: its path counts as line 0. 中文：一个文件的结果，路径本身算第 0 行。"""
    in_path = [(0, kind, shown) for _, kind, shown in findings(path, words)]
    return in_path + findings(text, words)


def test_tracked_files_name_no_private_address_home_directory_or_private_word():
    words = private_words()
    texts = tracked_texts()
    assert len(texts) > 500  # the listing really is the repository's. 中文：确实读到了整个仓库。
    found = [
        f"{path}:{number}: {kind}: {shown}"
        for path, text in texts.items()
        for number, kind, shown in file_findings(path, text, words)
        if (path, shown) not in ALLOWED
    ]
    assert found == [], "\n".join(found)


def test_every_allowed_entry_is_still_needed():
    texts = tracked_texts()
    for path, shown in ALLOWED:
        assert any(match == shown for _, _, match in findings(texts.get(path, ""))), (path, shown)


def _ipv4(*octets: int) -> str:
    # Built at run time, so this file itself names no such address. 中文：运行时拼出来，本文件里不出现这样的地址。
    return ".".join(map(str, octets))


@pytest.mark.parametrize(
    "text",
    [
        f"http://{_ipv4(10, 1, 2, 3)}:8000",
        _ipv4(10, 0, 0, 1),
        f"--base-url={_ipv4(172, 16, 0, 1)}",
        f"({_ipv4(172, 31, 255, 255)})",
        f"ssh user@{_ipv4(192, 168, 1, 20)}",
        _ipv4(100, 64, 0, 1),
        f"`{_ipv4(100, 127, 255, 254)}`",
        f"{_ipv4(100, 90, 1, 2)}/32",
        _ipv4(169, 254, 169, 254),
        f"api_eval_{_ipv4(10, 4, 4, 4)}_run.json",
        f"{_ipv4(192, 168, 7, 7)}.",
        ":".join(["fd7a", "115c", "a1e0", "", "1"]),
        "[" + ":".join(["fc00", "", "5"]) + "]",
    ],
)
def test_an_address_on_a_private_network_is_found(text):
    assert [kind for _, kind, _ in findings(text)] == ["private address"]


@pytest.mark.parametrize(
    "text",
    [
        _ipv4(8, 8, 8, 8),
        _ipv4(100, 63, 255, 255),
        _ipv4(100, 128, 0, 1),
        _ipv4(172, 15, 0, 1),
        _ipv4(172, 32, 0, 1),
        _ipv4(192, 169, 1, 1),
        _ipv4(11, 0, 0, 1),
        _ipv4(127, 0, 0, 1),
        _ipv4(110, 1, 2, 3),
        _ipv4(10, 2, 3, 4) + ".5",
        "1." + _ipv4(10, 0, 0, 1),
        "v" + _ipv4(10, 0, 0, 1),
        _ipv4(10, 1, 2, 3) + "a",
        "fd12",
        "fd12:3456",
        "feed:beef::1",
        "sha256:fdab:" + "0" * 4,
    ],
)
def test_a_public_address_or_a_version_number_is_not(text):
    assert findings(text) == []


def _home(*parts: str) -> str:
    return "".join(parts)


@pytest.mark.parametrize(
    "text",
    [
        _home("C:\\Users\\", "someone", "\\.ssh"),
        _home("c:/users/", "someone", "/AppData"),
        _home("D:\\\\Users\\\\", "some.one", "\\\\x"),
        _home("cd /mnt/c/Users/", "someone", "/"),
        _home("/home/", "someone", "/.local/bin/uv"),
        _home("ONNX_MODEL_DIR=/home/", "some_one", "/onnx"),
        _home("'/home/", "someone", "/courses.db'"),
        _home("/Users/", "someone", "/dev"),
        _home("\\\\wsl$\\Ubuntu-24.04\\home\\", "someone"),
        _home("\\\\wsl.localhost\\Ubuntu\\home\\", "someone", "\\x"),
    ],
)
def test_a_home_directory_is_found(text):
    assert [kind for _, kind, _ in findings(text)] == ["home directory"]


@pytest.mark.parametrize(
    "text",
    [
        "C:\\Users\\<you>\\.cloudflared",
        "C:\\Users\\<your-windows-user>\\x",
        "/mnt/c/Users/*/.ssh/id_ed25519",
        "%USERPROFILE%\\.ssh",
        "C:\\Users\\%USERNAME%\\x",
        "/home/$USER/x",
        "/home/${USER}/x",
        "/home/<user>/x",
        "C:\\Users\\Public\\Documents",
        "C:\\Users\\Default\\x",
        "C:\\Users\\...\\x",
        "~/neu-compass-data",
        "https://example.com/home/page",
        "/api/Users/me",
        "https://example.com/Users/x",
        "/mnt/h/neu-compass",
        "H:\\neu-compass",
        "/volume1/docker/neu-compass",
        "$HOME/neu-compass-data",
    ],
)
def test_a_placeholder_or_a_path_outside_home_is_not(text):
    assert findings(text) == []


def test_a_private_word_counts_as_a_whole_word_in_any_case_and_is_not_shown():
    words = ("examplehost", "exampleuser")
    found = findings(
        "ssh exampleuser@EXAMPLEHOST\nexamplehostname and myexampleuser\nchown exampleuser:docker",
        words,
    )
    assert [(number, kind) for number, kind, _ in found] == [
        (1, "private word"),
        (1, "private word"),
        (3, "private word"),
    ]
    assert all("example" not in shown for _, _, shown in found)


def test_a_file_is_reported_by_its_own_line_numbers_and_its_path_as_line_0():
    in_path, in_text = _ipv4(10, 9, 8, 7), _ipv4(192, 168, 0, 9)
    found = file_findings(f"eval/run_{in_path}.json", f"one\r\ntwo {in_text}\r\n", ())
    assert found == [(0, "private address", in_path), (2, "private address", in_text)]


def test_only_tracked_text_files_are_read(tmp_path):
    """Binary files, lock files and untracked files are left out. 中文：二进制、锁文件和未跟踪的文件不读。"""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    address = _ipv4(10, 1, 1, 1)
    (tmp_path / "notes.txt").write_bytes(f"see {address}\n".encode())
    (tmp_path / "picture.png").write_bytes(b"\x89PNG\x00" + address.encode())
    (tmp_path / "uv.lock").write_bytes(f'version = "{address}"\n'.encode())
    (tmp_path / "untracked.txt").write_bytes(f"see {address}\n".encode())
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "notes.txt", "picture.png", "uv.lock"], check=True
    )
    assert tracked_texts(tmp_path) == {"notes.txt": f"see {address}\n"}


def test_private_words_come_from_the_environment(monkeypatch):
    monkeypatch.setenv(PRIVATE_WORDS_ENV, " examplehost,exampleuser  other ")
    assert private_words() == ("examplehost", "exampleuser", "other")
    monkeypatch.delenv(PRIVATE_WORDS_ENV)
    assert private_words() == ()
