"""The repository is public: its tracked text files name no address on a private network and no one's home directory.

An evaluation run over the home network, a log pasted from WSL or a note on a deploy can carry an address on a private
network (RFC 1918, the shared space of RFC 6598 that Tailscale hands out, IPv4 and IPv6 link-local, an IPv6 unique
local address) or a path under someone's home directory (Windows, also as Git Bash, Cygwin and WSL write it, a WSL
share, Linux, macOS). Every tracked file is read, and every file that is not binary (UTF-16 with its byte order mark
counts as text) is searched for either, its path included. Placeholders do not count: a user name written `<you>`,
`*`, `$USER`, `%USERNAME%` or `...`, and accounts that belong to no one (GENERIC_ACCOUNTS: the shared profiles, a CI
runner, a container's user). Lock files are generated from package registries and are left out (their four-part
version numbers read as addresses). What looks like either and is neither, such as a well-known address, a version
number or a route of the site, goes into ALLOWED with its reason; an entry no file needs any more fails too.

A host name or an account can be checked as well without writing it here: list them in REPO_HYGIENE_PRIVATE_WORDS,
separated by commas or spaces. Each counts as a whole word in any case, and a failure names the file and line, not the
word. Unset, that check has nothing to look for.

中文：仓库是公开的，跟踪的文本文件里不能有内网地址（RFC 1918、Tailscale 用的 RFC 6598 共享地址段、IPv4 和 IPv6
链路本地、IPv6 唯一本地地址），也不能有某个人的用户目录（Windows，包括 Git Bash、Cygwin、WSL 的写法和 WSL 共享路径，
Linux、macOS）。逐个读跟踪的文件，不是二进制的都查（带字节序标记的 UTF-16 算文本），路径本身也查。占位写法不算：
`<you>`、`*`、`$USER`、`%USERNAME%`、`...`，以及不属于任何人的账号（GENERIC_ACCOUNTS：公用配置、CI 的 runner、容器
里的用户）。锁文件由包仓库生成，不查（四段的版本号像地址）。像地址或用户目录、其实都不是的（众所周知的地址、版本号、
网站的路由），写进 ALLOWED 并写明原因；哪一条已经用不上了也算失败。主机名、账号名不写进这里：放进环境变量
REPO_HYGIENE_PRIVATE_WORDS（逗号或空格隔开），按整词、不分大小写查，失败时只报文件和行号，不报是哪个词；不设就不查。
"""

from __future__ import annotations

import codecs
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

# Each part 0-255; not inside a longer number or a word (v10.1.2.3, a fifth part), but after or before `_`
# (run_<address>.json). 中文：每段 0–255；不算更长数字或单词里的一段（v10.1.2.3、第五段），前后是下划线的算。
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
PRIVATE_IPV4 = re.compile(
    r"(?<![A-Za-z0-9.])"
    rf"(?:10\.{_OCTET}|172\.(?:1[6-9]|2\d|3[01])|192\.168|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])|169\.254)"
    rf"\.{_OCTET}\.{_OCTET}"
    r"(?![A-Za-z0-9]|\.\d)"
)
# IPv6 unique local (RFC 4193) and link-local addresses, a zone (%eth0) after it or not. Written in words: a prefix
# written out here would match. 中文：IPv6 唯一本地和链路本地地址；这里不写出前缀，写出来会被自己查出来。
PRIVATE_IPV6 = re.compile(
    r"(?i)(?<![\w:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f])(?::[0-9a-f]{0,4}){2,7}(?![\w:])"
)
_NAME = r"[^\\/\s\"'`<>*%$|{}()\[\],;]+"
HOME_DIR = re.compile(
    # C:\Users\<name>, C:/Users, /mnt/c/Users (WSL), /cygdrive/c/Users (Cygwin), /c/Users (Git Bash).
    r"(?:(?i:\b[a-z]:|/mnt/[a-z]|/cygdrive/[a-z]|(?<![\w.~-])/[a-z])[\\/]+(?i:users)[\\/]+"
    rf"(?P<windows>{_NAME})"
    # A WSL share: \\wsl$\Ubuntu\home\<name>, //wsl.localhost/Ubuntu/home/<name>, doubled backslashes too.
    rf"|(?i:(?:\\\\|//)wsl(?:\$|\.localhost)[\\/]+[^\\/\s]+)[\\/]+home[\\/]+(?P<unc>{_NAME})"
    rf"|(?<![\w.~-])/home/(?P<linux>{_NAME})"
    rf"|(?<![\w.~-])/Users/(?P<mac>{_NAME}))"
)
# Accounts that are no one's: the shared Windows profiles, a CI runner, a container's or an image's user.
# 中文：不属于任何人的账号：Windows 公用配置、CI 的 runner、容器或镜像里的用户。
GENERIC_ACCOUNTS = frozenset(
    {
        "public", "default", "all", "administrator", "admin", "user", "username", "runner", "ubuntu", "vscode",
        "node", "appuser",
    }
)  # fmt: skip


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
            (number, "private address", match.group(0)) for match in PRIVATE_IPV6.finditer(line)
        ]
        for match in HOME_DIR.finditer(line):
            name = next(group for group in match.groups() if group is not None)
            if name.strip(".") and name.lower() not in GENERIC_ACCOUNTS:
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
    """Every tracked file but the lock files, by path. UTF-16 with its byte order mark is read as such; any other file
    with a NUL byte is binary and left out.

    中文：除锁文件外每个跟踪的文件，按路径。带字节序标记的 UTF-16 照 UTF-16 读；别的含 NUL 字节的文件算二进制，不读。
    """
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
    ).stdout
    texts = {}
    for raw in listing.split(b"\0"):
        path = os.fsdecode(raw)
        file = root / path
        if not path or path in GENERATED or not file.is_file():
            continue
        data = file.read_bytes()
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            texts[path] = data.decode("utf-16", errors="replace")
        elif b"\0" not in data:
            texts[path] = data.decode("utf-8", errors="replace")
    return texts


def file_findings(path: str, text: str, words: tuple[str, ...]) -> list[tuple[int, str, str]]:
    """A file's findings: its path counts as line 0. 中文：一个文件的结果，路径本身算第 0 行。"""
    in_path = [(0, kind, shown) for _, kind, shown in findings(path, words)]
    return in_path + findings(text, words)


def scan(texts: dict[str, str], words: tuple[str, ...]) -> list[str]:
    """Every finding not in ALLOWED, as path:line: kind: what. 中文：ALLOWED 以外的每个结果。"""
    return [
        f"{path}:{number}: {kind}: {shown}"
        for path, text in texts.items()
        for number, kind, shown in file_findings(path, text, words)
        if (path, shown) not in ALLOWED
    ]


def test_tracked_files_name_no_private_address_home_directory_or_private_word():
    texts = tracked_texts()
    # The listing really is the repository's. 中文：确实读到了这个仓库。
    assert {"README.md", "pyproject.toml", "tests/test_repo_hygiene.py"} <= texts.keys()
    # The words stay out of this frame's locals, which pytest --showlocals would print.
    # 中文：私有词不放进本函数的局部变量（pytest --showlocals 会打印它们）。
    found = scan(texts, private_words())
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
        _ipv4(10, 255, 255, 255),
        ":".join(["fd7a", "115c", "a1e0", "", "1"]),
        "[" + ":".join(["fc00", "", "5"]) + "]",
        ":".join(["fe80", "", "1c2b", "3d4e"]) + "%eth0",
        ":".join(["febf", "", "1"]),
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
        _ipv4(10, 300, 1, 1),
        _ipv4(192, 168, 1, 256),
        "fd12",
        "fd12:3456",
        "feed:beef::1",
        ":".join(["fec0", "", "1"]),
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
        _home("//wsl$/Ubuntu/home/", "someone", "/x"),
        _home("\\\\\\\\wsl$\\\\Ubuntu\\\\home\\\\", "someone"),
        _home("/c/Users/", "someone", "/AppData"),
        _home("/cygdrive/c/Users/", "someone"),
        _home("scp host:/Users/", "someone", "/x"),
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
        "/home/runner/work/neu-compass",
        "/home/appuser/.cache",
        "/home/user/x",
        "C:\\Users\\Administrator\\x",
        "C:\\Users\\All Users\\x",
        "/c/Program Files/Git",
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
    """Binary files, lock files and untracked files are left out; UTF-16 with its byte order mark is read (Windows
    PowerShell 5.1's `>` writes it). 中文：二进制、锁文件和未跟踪的文件不读；带字节序标记的 UTF-16 照读。"""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    address = _ipv4(10, 1, 1, 1)
    (tmp_path / "notes.txt").write_bytes(f"see {address}\n".encode())
    (tmp_path / "log16.txt").write_bytes(
        codecs.BOM_UTF16_LE + f"see {address}\r\n".encode("utf-16-le")
    )
    (tmp_path / "picture.png").write_bytes(b"\x89PNG\x00" + address.encode())
    (tmp_path / "uv.lock").write_bytes(f'version = "{address}"\n'.encode())
    (tmp_path / "untracked.txt").write_bytes(f"see {address}\n".encode())
    tracked = ["notes.txt", "log16.txt", "picture.png", "uv.lock"]
    subprocess.run(["git", "-C", str(tmp_path), "add", *tracked], check=True)
    texts = tracked_texts(tmp_path)
    assert texts == {"notes.txt": f"see {address}\n", "log16.txt": f"see {address}\r\n"}
    assert [kind for _, kind, _ in file_findings("log16.txt", texts["log16.txt"], ())] == [
        "private address"
    ]


def test_private_words_come_from_the_environment(monkeypatch):
    monkeypatch.setenv(PRIVATE_WORDS_ENV, " examplehost,exampleuser  other ")
    assert private_words() == ("examplehost", "exampleuser", "other")
    monkeypatch.delenv(PRIVATE_WORDS_ENV)
    assert private_words() == ()
