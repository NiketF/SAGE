"""Collect release licensing from the actual PyInstaller one-directory bundle."""
import ast
from concurrent.futures import ThreadPoolExecutor
import tomllib
import hashlib
import importlib.metadata as metadata
from pathlib import Path
import shutil
import sys
import tarfile
from urllib.request import urlopen
from zipfile import ZipFile, ZIP_STORED

ROOT = Path(__file__).resolve().parents[2]
QT = "6.12.0"  # Reviewed wheel/source pairing. Review again before upgrading.
QT_MODULES = {"Qt6Core.dll", "Qt6Gui.dll", "Qt6Network.dll", "Qt6Svg.dll", "Qt6Widgets.dll"}
QT_COMPONENTS = ("qtbase", "qtsvg", "qtimageformats", "qttranslations")
QT_FILES = {
    "generic/qtuiotouchplugin.dll", "iconengines/qsvgicon.dll",
    "imageformats/qgif.dll", "imageformats/qicns.dll", "imageformats/qico.dll",
    "imageformats/qjpeg.dll", "imageformats/qsvg.dll", "imageformats/qtga.dll",
    "imageformats/qtiff.dll", "imageformats/qwbmp.dll", "imageformats/qwebp.dll",
    "networkinformation/qnetworklistmanager.dll", "platforms/qdirect2d.dll",
    "platforms/qminimal.dll", "platforms/qoffscreen.dll", "platforms/qwindows.dll",
    "styles/qmodernwindowsstyle.dll", "tls/qcertonlybackend.dll",
    "tls/qopensslbackend.dll", "tls/qschannelbackend.dll",
}

def fetch(url, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with urlopen(url, timeout=120) as response, path.open("wb") as stream:
        shutil.copyfileobj(response, stream)
    if not path.stat().st_size:
        raise RuntimeError(f"Empty download: {url}")

def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def source_archive(url, cache, notices):
    archive = cache / url.rsplit("/", 1)[1]
    checksum = urlopen(url + ".sha256", timeout=60).read().decode().split()[0].lower()
    if len(checksum) != 64:
        raise RuntimeError(f"Invalid source checksum for {url}")
    if not archive.exists() or sha256(archive) != checksum:
        # The official download service may redirect to a slow or incomplete mirror.
        mirror = url.replace("https://download.qt.io/", "https://qt.mirror.constant.com/")
        mirror = mirror.replace("/official_releases/qt/", "/archive/qt/")
        for candidate in (mirror, url):
            try:
                fetch(candidate, archive)
                if sha256(archive) == checksum:
                    break
            except (OSError, RuntimeError):
                pass
        else:
            raise RuntimeError(f"Could not obtain checksum-matching source: {archive.name}")
    with tarfile.open(archive, "r:xz") as source:
        for member in source:
            relative = Path(member.name)
            if not member.isfile() or relative.is_absolute() or ".." in relative.parts:
                continue
            name = relative.name.lower()
            if ("LICENSES" in relative.parts or name.startswith(("license", "copying", "notice"))
                or name in {"qt_attribution.json", "copyright", "copyright.txt"}):
                target = notices / "upstream" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as inp, target.open("wb") as out:
                    shutil.copyfileobj(inp, out)
    return archive, checksum

def wheel_notices(name, output):
    dist = metadata.distribution(name)
    files = [f for f in dist.files or () if any(
        part.lower().startswith(("license", "copying", "notice", "copyright"))
        for part in f.parts) and ".." not in f.parts and dist.locate_file(f).is_file()]
    for f in files:
        dest = output / name / f
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(dist.locate_file(f), dest)
    return dist.version, bool(files)

def rust_notices(notices):
    """Conservative notices for the published Tokenizers Python Cargo lock."""
    tokenizers = notices / "tokenizers"
    lock = tomllib.loads((tokenizers / "Cargo.lock").read_text(encoding="utf-8"))
    cache = ROOT / "build/license-sources/rust"
    cache.mkdir(parents=True, exist_ok=True)
    def collect(package):
        name, version = package["name"], package["version"]
        if not package.get("source"):
            return None  # Local tokenizers workspace packages, covered separately.
        if package["source"] != "registry+https://github.com/rust-lang/crates.io-index":
            raise RuntimeError(f"Unreviewed Rust source: {package['source']}")
        stem = f"{name}-{version}"
        path = cache / f"{stem}.crate"
        url = f"https://static.crates.io/crates/{name}/{stem}.crate"
        if not path.exists() or sha256(path) != package["checksum"]:
            fetch(url, path)
        if sha256(path) != package["checksum"]:
            raise RuntimeError(f"Rust source checksum mismatch: {stem}")
        with tarfile.open(path, "r:gz") as crate:
            members = [m for m in crate.getmembers() if m.isfile()]
            manifest = crate.extractfile(f"{stem}/Cargo.toml").read()
            meta = tomllib.loads(manifest.decode())["package"]
            explicit = meta.get("license-file")
            files = {f"{stem}/Cargo.toml": manifest}
            for member in members:
                p = Path(member.name)
                if not p.is_absolute() and ".." not in p.parts and (
                    p.name.lower().startswith(("license", "licence", "copying", "notice", "copyright", "authors")) or
                    (explicit and member.name == f"{stem}/{explicit}")):
                    files[member.name] = crate.extractfile(member).read()
            # Two published crates omit their license files; retrieve them from
            # the precise source commits recorded in their crate VCS metadata.
            fallback = {
                "number_prefix-0.4.0": ("ogham/rust-number-prefix", "eb6ebd215d50df1b199737f0356b988bebaedc84", ("LICENCE",)),
                "wasip2-1.0.1+wasi-0.2.4": ("bytecodealliance/wasi-rs", "3da562c06214feafc14d37bf290671636caa6718",
                    ("LICENSE-APACHE", "LICENSE-Apache-2.0_WITH_LLVM-exception", "LICENSE-MIT")),
            }
            if stem in fallback:
                repo, commit, names = fallback[stem]
                for filename in names:
                    upstream = f"https://raw.githubusercontent.com/{repo}/{commit}/{filename}"
                    files[f"{stem}/{filename}"] = urlopen(upstream, timeout=60).read()
                files[f"{stem}/LICENSE-SOURCE.txt"] = (f"https://github.com/{repo}/tree/{commit}\n").encode()
            return stem, meta.get("license", "See license file"), files, url
    fetch("https://raw.githubusercontent.com/huggingface/tokenizers/v0.22.1/tokenizers/LICENSE",
          tokenizers / "Rust-library-LICENSE")
    rows = []
    missing = []
    with ThreadPoolExecutor(max_workers=12) as pool, ZipFile(tokenizers / "Rust-crate-notices.zip", "w") as out:
        for result in pool.map(collect, lock["package"]):
            if result is None:
                continue
            stem, license_name, files, url = result
            rows.append(f"{stem} | {license_name} | {url}")
            if len(files) == 1:
                missing.append(stem)
            for name, data in files.items():
                out.writestr(name, data)
        out.writestr("INVENTORY.txt", "\n".join(rows) + "\n")
        out.writestr("REVIEW-MISSING-LICENSE-FILES.txt", "\n".join(missing) + "\n")
    print(f"Tokenizers source-lock inventory: {len(rows)} crates; {len(missing)} need license-file review.")
    if missing:
        raise RuntimeError("Missing crate license files: " + ", ".join(missing))

def main(bundle, freezer, source_zip):
    if not (bundle / "SAGE.exe").is_file():
        raise RuntimeError("No frozen application to inspect")
    internal = bundle / "_internal"
    qt = internal / "PySide6"
    for name in ("PySide6-Essentials", "shiboken6"):
        if metadata.version(name) != QT:
            raise RuntimeError(f"Unreviewed {name} version; expected {QT}")
    from PySide6.QtCore import qVersion
    if qVersion() != QT:
        raise RuntimeError("Qt binary and source versions differ")
    dlls = {p.name for p in qt.glob("Qt6*.dll")}
    plugins = {p.relative_to(qt / "plugins").as_posix() for p in (qt / "plugins").rglob("*.dll")}
    if dlls != QT_MODULES or plugins - QT_FILES:
        raise RuntimeError(f"Qt payload changed; review licenses first: DLLs={dlls}, plugins={plugins-QT_FILES}")
    notices = bundle / "licenses"
    notices.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "LICENSE.md", bundle / "LICENSE.md")
    shutil.copyfile(ROOT / "packaging/windows/THIRD_PARTY_NOTICES.txt", bundle / "THIRD_PARTY_NOTICES.txt")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python-LICENSE.txt")
    for file in (Path(sys.base_prefix) / "tcl").rglob("license.terms"):
        dest = notices / "Tcl-Tk" / file.relative_to(Path(sys.base_prefix) / "tcl")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dest)

    # Read the frozen Python archive's input list, not every globally installed package.
    _, entries = ast.literal_eval((freezer / "PYZ-00.toc").read_text(encoding="utf-8"))
    mapping = metadata.packages_distributions()
    modules = {entry[0].split(".")[0] for entry in entries if entry[1] and "site-packages" in str(entry[1]).lower()}
    modules |= {p.name for p in internal.iterdir() if p.is_dir() and p.name in mapping}
    packages = {"PySide6-Essentials", "shiboken6", "sqlite-vec", "tokenizers", "pyinstaller"}
    for module in sorted(modules):
        if module.startswith("_pyi") or module == "sage":
            continue
        if not mapping.get(module):
            raise RuntimeError(f"Unmapped bundled Python package: {module}")
        packages.update(n.replace("_", "-") for n in mapping[module])
    versions = []
    for name in sorted(packages, key=str.lower):
        version, found = wheel_notices(name, notices)
        versions.append(f"{name}=={version}")
        if not found and name.lower().replace("_", "-") not in {"sqlite-vec", "tokenizers"}:
            raise RuntimeError(f"Missing wheel license for {name} {version}")
    for name, version, repo, names in (
        ("sqlite-vec", "0.1.6", "asg017/sqlite-vec", ("LICENSE-MIT", "LICENSE-APACHE")),
        ("tokenizers", "0.22.1", "huggingface/tokenizers", ("LICENSE",)),
    ):
        if metadata.version(name) != version:
            raise RuntimeError(f"Review licenses for new {name} version")
        for filename in names:
            fetch(f"https://raw.githubusercontent.com/{repo}/v{version}/{filename}", notices / name / filename)
    fetch("https://raw.githubusercontent.com/huggingface/tokenizers/v0.22.1/bindings/python/Cargo.lock",
          notices / "tokenizers" / "Cargo.lock")
    rust_notices(notices)
    # Qt publishes the bundled software renderer's third-party attribution separately.
    fetch("https://doc.qt.io/qt-6.12/qt-attribution-llvmpipe.html", notices / "Mesa-llvmpipe-attribution.html")
    cache = ROOT / "build/license-sources"
    qt_base = f"https://download.qt.io/official_releases/qt/6.12/{QT}/submodules"
    urls = [f"{qt_base}/{module}-everywhere-src-{QT}.tar.xz" for module in QT_COMPONENTS]
    urls += [f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{QT}-src/pyside-setup-everywhere-src-{QT}.tar.xz"]
    source_zip.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(source_zip, "w", compression=ZIP_STORED) as output:
        manifest = []
        for url in urls:
            archive, checksum = source_archive(url, cache, notices)
            output.write(archive, archive.name)
            manifest.append(f"{checksum}  {archive.name}  {url}")
        output.writestr("SOURCE-SHA256.txt", "\n".join(manifest) + "\n")
        output.write(ROOT / "packaging/windows/THIRD_PARTY_NOTICES.txt", "THIRD_PARTY_NOTICES.txt")
    if not list(notices.rglob("LGPL-3.0-only.txt")) or not list(notices.rglob("GPL-3.0-only.txt")):
        raise RuntimeError("Missing Qt LGPL/GPL license texts")
    (notices / "versions.txt").write_text(
        f"Python {sys.version.split()[0]}\nQt {QT}\n" + "\n".join(versions) + "\n", encoding="utf-8")
    (notices / "binary-inventory.txt").write_text("\n".join(
        f"{sha256(p)}  {p.relative_to(bundle).as_posix()}"
        for p in sorted(bundle.rglob("*"))
        if p.is_file() and p.suffix.lower() in {".dll", ".pyd", ".exe"}
    ) + "\n", encoding="utf-8")
    print("License files and corresponding Qt source archive prepared:", source_zip)

if __name__ == "__main__":
    main(*(Path(arg).resolve() for arg in sys.argv[1:]))
