"""Build a source release and restore media without transferring a local profile."""

import argparse
import shutil
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .workspace_lock import WorkspaceLock

APP = Path(__file__).resolve().parent.parent
_RELEASE_FILES = (
    "README.md", "CHANGELOG.md", "使用报告.md", "requirements.in", "requirements.lock", "requirements.txt",
    "launch.cmd", "启动工作台.bat", "frontend/index.html", "frontend/package.json", "frontend/package-lock.json",
    "frontend/tsconfig.json", "frontend/vite.config.ts", "frontend/eslint.config.js", "frontend/playwright.config.ts",
    "frontend/public/sop.html", "studio/tools/comfy_h3_workflow.json", "studio/tools/comfy_h3_workflow.map.json",
)
_SOURCE_DIRS = {
    "backend": {".py"}, "studio": {".py"}, "frontend/src": {".ts", ".tsx", ".css"},
    "frontend/e2e": {".py", ".ts"},
}
_MATERIAL_DIRS = {"01_剧情和分镜", "02_图片", "03_视频", "04_声音", "05_成片", "06_脚本"}
_MATERIAL_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi",
    ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".aif", ".aiff", ".wma",
    ".md", ".txt", ".csv", ".srt", ".vtt",
}
_PRIVATE = {"token", "auth", "credentials", "secrets", "secrets.env", "local_settings", "appdata"}


def _source_files(base: Path, suffixes: set[str]):
    if base.resolve() != base:
        return
    for sample in base.rglob("*"):
        parts = sample.relative_to(base).parts
        if any(part.startswith(".") or part == "__pycache__" for part in parts):
            continue
        # The project has a credential implementation (studio/secrets.py), no local secret modules.
        if sample.suffix in suffixes and sample.resolve() == sample and sample.is_file() and (
            sample.stem.casefold() not in _PRIVATE or sample == APP / "studio/secrets.py"
        ):
            yield sample


def package(output: Path) -> None:
    paths = {APP / name: f"{APP.name}/{name}" for name in _RELEASE_FILES}
    for directory, suffixes in _SOURCE_DIRS.items():
        for path in _source_files(APP / directory, suffixes):
            paths[path] = f"{APP.name}/{path.relative_to(APP).as_posix()}"
    for name in ("启动工作台.cmd", "开发模式.cmd"):
        paths[APP.parent / name] = name
    for name in ("render_blend.py", "make_25d_scene.py"):
        relative = f"bland/tools/{name}"
        renderer = APP.parent / relative
        if renderer.is_file():
            paths[renderer] = relative
    if any(not path.is_file() or path.resolve() != path for path in paths):
        raise ValueError("发布源缺失或存在重定向路径")
    with ZipFile(output, mode="x", compression=ZIP_DEFLATED) as archive:
        for path, name in sorted(paths.items(), key=lambda entry: entry[1]):
            archive.write(path, name)


def restore_materials(source: Path, destination: Path) -> int:
    source, destination = source.resolve(strict=True), destination.resolve()
    if not source.is_dir() or destination == source or destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError("离线恢复需要两个不同且互不包含的工作区")
    with WorkspaceLock(destination):
        return _copy_materials(source, destination)


def _copy_materials(source: Path, destination: Path) -> int:
    written = 0
    for project in source.iterdir():
        if not project.is_dir() or project.resolve() != project or project.name.startswith("."):
            continue
        for directory in _MATERIAL_DIRS:
            for sample in _source_files(project / directory, _MATERIAL_SUFFIXES):
                relative = sample.relative_to(source)
                if any(part.casefold() in _PRIVATE for part in relative.parts) or sample.name.endswith(".meta.json"):
                    continue
                target = destination / relative
                if target.resolve() != target or target.exists():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with target.open("xb") as writer, sample.open("rb") as reader:
                        shutil.copyfileobj(reader, writer)
                except FileExistsError:
                    continue
                written += 1
    return written


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("package")
    build.add_argument("output", type=Path)
    restore = commands.add_parser("restore-materials")
    restore.add_argument("source", type=Path)
    restore.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    if args.command == "package":
        package(args.output)
        print(f"发布包：{args.output}")
    else:
        print(f"已复制 {restore_materials(args.source, args.destination)} 个素材文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
