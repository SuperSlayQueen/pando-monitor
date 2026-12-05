"""Build a server source archive, deliberately excluding credentials and data."""
from __future__ import annotations

import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "main.py", "hosted.py", "healthcheck.py", "doctor.py", "setup.py", "requirements.txt",
    "Dockerfile", "docker-compose.yml", ".dockerignore", ".gitignore", ".env.example", "README.md",
)


def build_archive(output: Path | None = None) -> Path:
    output = output or ROOT / "deployment" / "pando-source.tar.gz"
    output.parent.mkdir(parents=True, exist_ok=True)
    paths = [ROOT / name for name in FILES]
    for folder in (ROOT / "app", ROOT / "scripts"):
        paths.extend(p for p in folder.rglob("*") if p.is_file()
                     and "__pycache__" not in p.parts and p.suffix in {".py", ".sh", ".yaml"})
    with tarfile.open(output, "w:gz") as archive:
        for path in sorted(set(paths)):
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError("Archive files must stay inside the project")
            relative = path.relative_to(ROOT)
            if path.name.startswith(".env") and path.name != ".env.example":
                raise ValueError("Credentials cannot be packaged")
            info = archive.gettarinfo(str(path), arcname="pando/" + relative.as_posix())
            info.mode = 0o755 if path.suffix == ".sh" else 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with path.open("rb") as source:
                archive.addfile(info, source)
    return output


if __name__ == "__main__":
    print(build_archive())
