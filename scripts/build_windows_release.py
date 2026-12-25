from __future__ import annotations

import ast
import hashlib
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import __version__  # noqa: E402

CACHE_DIR = ROOT / ".cache" / "win_bundle_cache"
EMBED_ZIP = CACHE_DIR / "python-3.11.9-embed-amd64.zip"
WHEELS_DIR = CACHE_DIR / "wheels"
RELEASE_NAME = f"单招线索雷达-Windows版-v{__version__}"
OUT_ROOT = ROOT / "handoff"
RELEASE_DIR = OUT_ROOT / RELEASE_NAME
RELEASE_ZIP = OUT_ROOT / f"{RELEASE_NAME}.zip"

EXPECTED_BATS = [
    "1_首次安装.bat",
    "2_启动系统.bat",
    "3_环境检查.bat",
    "4_停止系统.bat",
]

EXPECTED_DOCS = [
    "中文操作说明书.md",
    "WorkBuddy部署提示词.md",
    "常见错误排查.md",
]

EXTRA_RELEASE_DOCS = [
    "版本说明.md",
]

# 交付文档严格禁止泄露的个人路径、真实库统计与宽泛杀毒白名单建议（正则匹配避免误伤端口 8766）
DOC_FORBIDDEN_REGEXES = (
    ("/Users/", r"/users/"),
    ("deepseek-harness", r"deepseek-harness"),
    ("个人用户名路径", r"(?:^|[/\\])smile(?:[/\\]|$)"),
    ("真实库线索数766", r"(?<!\d)766(?!\d)"),
    ("真实库证据数782", r"(?<!\d)782(?!\d)"),
    ("真实库湖南数343", r"(?<!\d)343(?!\d)"),
    ("杀毒白名单建议", r"白名单"),
    ("杀毒信任区建议", r"信任区"),
)


def find_doc_forbidden_matches(text: str) -> List[str]:
    hits: List[str] = []
    for label, pattern in DOC_FORBIDDEN_REGEXES:
        if re.search(pattern, text, flags=re.IGNORECASE):
            hits.append(label)
    return hits


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_text_crlf(src: Path, dst: Path) -> None:
    text = src.read_text(encoding="utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(normalized.encode("utf-8"))


def _copy_tree_filtered(src_dir: Path, dst_dir: Path, allowed_suffixes: Tuple[str, ...]) -> int:
    count = 0
    for item in sorted(src_dir.rglob("*")):
        if item.is_dir():
            continue
        if any(part in ("__pycache__", ".git", ".venv", ".cache") for part in item.parts):
            continue
        if item.name == ".DS_Store" or item.suffix.lower() not in allowed_suffixes:
            continue
        rel = item.relative_to(src_dir)
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        count += 1
    return count


def _assemble_offline_python(runtime_py_dir: Path) -> List[str]:
    if not EMBED_ZIP.is_file():
        raise FileNotFoundError(f"缺少 Windows 嵌入式 Python 缓存：{EMBED_ZIP}")
    wheels = sorted(WHEELS_DIR.glob("*.whl"))
    if len(wheels) < 4:
        raise FileNotFoundError(f"Windows 离线 wheel 不完整：{wheels}")

    runtime_py_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(EMBED_ZIP, "r") as zf:
        zf.extractall(runtime_py_dir)

    pth_path = runtime_py_dir / "python311._pth"
    pth_content = "\r\n".join([
        "python311.zip",
        ".",
        r"..\..",
        r"Lib\site-packages",
        "import site",
        "",
    ])
    pth_path.write_bytes(pth_content.encode("utf-8"))

    site_packages = runtime_py_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)

    wheel_manifest: List[str] = [
        f"release-version: v{__version__}",
        f"python-embed: {EMBED_ZIP.name} sha256={_sha256(EMBED_ZIP)}",
    ]
    for whl in wheels:
        wheel_manifest.append(f"wheel: {whl.name} sha256={_sha256(whl)}")
        with zipfile.ZipFile(whl, "r") as wz:
            for member in wz.infolist():
                name = member.filename
                if ".data/headers/" in name or name.endswith("/"):
                    continue
                dest = (site_packages / name).resolve()
                dest.relative_to(site_packages.resolve())
                dest.parent.mkdir(parents=True, exist_ok=True)
                with wz.open(member, "r") as src_f, open(dest, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)

    info_path = runtime_py_dir.parent / "RUNTIME_INFO.txt"
    info_path.write_bytes(("\r\n".join(wheel_manifest) + "\r\n").encode("utf-8"))
    return wheel_manifest


def _build_zip(src_dir: Path, zip_path: Path) -> int:
    if zip_path.exists():
        zip_path.unlink()
    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in sorted(src_dir.rglob("*")):
            if item.name == ".DS_Store":
                continue
            arcname = f"{src_dir.name}/{item.relative_to(src_dir).as_posix()}"
            if item.is_dir():
                if not any(item.iterdir()):
                    zf.writestr(arcname + "/", b"")
                continue
            zf.write(item, arcname)
            file_count += 1
    return file_count


def audit_zip(zip_path: Path) -> Dict[str, object]:
    forbidden_substrings = (
        "chrome-profile",
        "radar.db",
        "server.pid",
        "server.stop",
        "server.log",
        ".git/",
        ".venv/",
        ".cache/",
        "task-notifier",
        "workbuddy-gateway",
        "__pycache__",
        ".DS_Store",
        "start.sh",
        "启动单招线索雷达.command",
    )
    forbidden_suffixes = (".db", ".db-wal", ".db-shm", ".pyc", ".pyo", ".dylib", ".so")
    required_paths = [
        f"{RELEASE_NAME}/1_首次安装.bat",
        f"{RELEASE_NAME}/2_启动系统.bat",
        f"{RELEASE_NAME}/3_环境检查.bat",
        f"{RELEASE_NAME}/4_停止系统.bat",
        f"{RELEASE_NAME}/中文操作说明书.md",
        f"{RELEASE_NAME}/WorkBuddy部署提示词.md",
        f"{RELEASE_NAME}/常见错误排查.md",
        f"{RELEASE_NAME}/docs/版本说明.md",
        f"{RELEASE_NAME}/app/__init__.py",
        f"{RELEASE_NAME}/app/server.py",
        f"{RELEASE_NAME}/app/platform_utils.py",
        f"{RELEASE_NAME}/app/scoring.py",
        f"{RELEASE_NAME}/app/scoring_v4.py",
        f"{RELEASE_NAME}/collector/douyin_collector.py",
        f"{RELEASE_NAME}/scripts/win_helper.py",
        f"{RELEASE_NAME}/web/index.html",
        f"{RELEASE_NAME}/web/app.js",
        f"{RELEASE_NAME}/web/styles.css",
        f"{RELEASE_NAME}/runtime/python/python.exe",
        f"{RELEASE_NAME}/runtime/python/python311.dll",
        f"{RELEASE_NAME}/runtime/python/python311._pth",
        f"{RELEASE_NAME}/runtime/python/sqlite3.dll",
        f"{RELEASE_NAME}/runtime/python/_sqlite3.pyd",
        f"{RELEASE_NAME}/runtime/python/vcruntime140.dll",
        f"{RELEASE_NAME}/runtime/python/vcruntime140_1.dll",
        f"{RELEASE_NAME}/runtime/python/Lib/site-packages/playwright/driver/node.exe",
        f"{RELEASE_NAME}/runtime/python/Lib/site-packages/playwright/driver/package/cli.js",
        f"{RELEASE_NAME}/runtime/python/Lib/site-packages/greenlet/_greenlet.cp311-win_amd64.pyd",
        f"{RELEASE_NAME}/runtime/python/Lib/site-packages/pyee/__init__.py",
        f"{RELEASE_NAME}/runtime/python/Lib/site-packages/typing_extensions.py",
    ]

    violations: List[str] = []
    bat_issues: List[str] = []
    doc_issues: List[str] = []
    syntax_errors: List[str] = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        for name in sorted(names):
            low = name.lower()
            for bad in forbidden_substrings:
                if bad.lower() in low:
                    violations.append(f"命中禁用路径/关键字({bad}): {name}")
            if not name.endswith("/") and any(low.endswith(suf) for suf in forbidden_suffixes):
                violations.append(f"命中禁用后缀: {name}")
            if Path(name).name.lower() in ("cookies", "cookies-journal", "login data", "web data", "local state"):
                violations.append(f"疑似浏览器凭证文件: {name}")

            if name.endswith(".bat"):
                raw = zf.read(name)
                if raw.startswith(b"\xef\xbb\xbf"):
                    bat_issues.append(f"含 UTF-8 BOM: {name}")
                if b"\n" in raw.replace(b"\r\n", b""):
                    bat_issues.append(f"含非 CRLF 换行: {name}")
                try:
                    bat_text = raw.decode("utf-8")
                    if re.search(r"结束.{0,8}python\.exe", bat_text, flags=re.IGNORECASE):
                        bat_issues.append(f"含笼统结束 python.exe 提示: {name}")
                except UnicodeDecodeError:
                    bat_issues.append(f"非合法 UTF-8: {name}")

            # 交付文档脱敏与版本号一致性审计（仅扫描交付根目录和 docs/ 下的文档）
            is_delivery_doc = (
                name.endswith(".md")
                and not name.startswith(f"{RELEASE_NAME}/runtime/")
            )
            if is_delivery_doc:
                text = zf.read(name).decode("utf-8")
                for hit in find_doc_forbidden_matches(text):
                    doc_issues.append(f"交付文档含敏感/禁止内容({hit}): {name}")
                if f"v{__version__}" not in text:
                    doc_issues.append(f"交付文档缺少统一版本号 v{__version__}: {name}")

            if name.startswith((f"{RELEASE_NAME}/app/", f"{RELEASE_NAME}/collector/", f"{RELEASE_NAME}/scripts/")) and name.endswith(".py"):
                try:
                    ast.parse(zf.read(name).decode("utf-8"), filename=name)
                except SyntaxError as exc:
                    syntax_errors.append(f"{name}: {exc}")

        missing = [p for p in required_paths if p not in names]
        pth_text = (
            zf.read(f"{RELEASE_NAME}/runtime/python/python311._pth").decode("utf-8")
            if f"{RELEASE_NAME}/runtime/python/python311._pth" in names
            else ""
        )
        if "..\\.." not in pth_text or "Lib\\site-packages" not in pth_text or "import site" not in pth_text:
            violations.append("python311._pth 缺少项目根路径或 site-packages 配置")

        init_text = (
            zf.read(f"{RELEASE_NAME}/app/__init__.py").decode("utf-8")
            if f"{RELEASE_NAME}/app/__init__.py" in names
            else ""
        )
        if f'__version__ = "{__version__}"' not in init_text:
            violations.append(f"app/__init__.py 版本号与交付版本 v{__version__} 不一致")

    return {
        "ok": not (violations or missing or bat_issues or doc_issues or syntax_errors),
        "version": __version__,
        "total_entries": len(names),
        "zip_size_bytes": zip_path.stat().st_size,
        "zip_sha256": _sha256(zip_path),
        "missing": missing,
        "violations": violations,
        "bat_issues": bat_issues,
        "doc_issues": doc_issues,
        "syntax_errors": syntax_errors,
    }


def main() -> int:
    import tempfile

    OUT_ROOT.mkdir(parents=True, exist_ok=True)

    # 先在临时目录完成构建与完整审计，全部通过后再落盘到 handoff/，且不删除其他历史版本的交付包
    with tempfile.TemporaryDirectory(prefix="danzhao-win-stage-") as stage_root:
        stage_dir = Path(stage_root) / RELEASE_NAME
        stage_zip = Path(stage_root) / f"{RELEASE_NAME}.zip"
        stage_dir.mkdir(parents=True, exist_ok=True)

        app_count = _copy_tree_filtered(ROOT / "app", stage_dir / "app", (".py",))
        collector_count = _copy_tree_filtered(ROOT / "collector", stage_dir / "collector", (".py", ".txt"))
        web_count = _copy_tree_filtered(ROOT / "web", stage_dir / "web", (".html", ".js", ".css", ".svg", ".png", ".ico", ".json"))

        (stage_dir / "scripts").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "scripts" / "win_helper.py", stage_dir / "scripts" / "win_helper.py")

        for bat_name in EXPECTED_BATS:
            _copy_text_crlf(ROOT / "windows" / bat_name, stage_dir / bat_name)
        for doc_name in EXPECTED_DOCS:
            shutil.copy2(ROOT / "windows" / doc_name, stage_dir / doc_name)

        docs_dir = stage_dir / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        for extra_doc in EXTRA_RELEASE_DOCS:
            shutil.copy2(ROOT / "windows" / extra_doc, docs_dir / extra_doc)

        # 仅建空数据目录结构（绝不拷贝任何真实数据库、登录态或日志）
        (stage_dir / "data" / "logs").mkdir(parents=True, exist_ok=True)
        (stage_dir / "data" / "exports").mkdir(parents=True, exist_ok=True)

        manifest = _assemble_offline_python(stage_dir / "runtime" / "python")
        zipped_files = _build_zip(stage_dir, stage_zip)
        audit = audit_zip(stage_zip)

        print(f"Release Ver : v{__version__}")
        print(f"Copied      : app={app_count}, collector={collector_count}, web={web_count}, zipped_files={zipped_files}")
        for line in manifest:
            print(f"  {line}")
        print(f"Audit OK    : {audit['ok']} (entries={audit['total_entries']})")
        if not audit["ok"]:
            print("Audit issues:", audit)
            return 1

        # 审计通过后，仅替换当前版本的输出目录与 ZIP（保留历史版本交付包便于回退）
        if RELEASE_DIR.exists():
            shutil.rmtree(RELEASE_DIR)
        if RELEASE_ZIP.exists():
            RELEASE_ZIP.unlink()
        shutil.move(str(stage_dir), str(RELEASE_DIR))
        shutil.move(str(stage_zip), str(RELEASE_ZIP))

    print(f"Release Dir : {RELEASE_DIR}")
    print(f"Release ZIP : {RELEASE_ZIP} ({audit['zip_size_bytes'] / (1024 * 1024):.2f} MB)")
    print(f"ZIP SHA256  : {audit['zip_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
