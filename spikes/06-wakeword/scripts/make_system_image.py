#!/usr/bin/env python3
"""Stage the two WakeNet models into the SYSTEM LittleFS image and measure what is left (spike S6, plan 01-15).

  make_system_image.py [--base-tree DIR] [--esp-sr DIR] [--drop REL ...] [--models NAME ...] [--out FILE] [--report FILE]

The board's `system` partition is 3000K (0x2ee000 = 3072000 bytes of 4096-byte blocks). The product fills it:
the tree it ships uses 729 of the 750 blocks. The models go into the tree as ONE packed file, `/srmodels.bin`,
made by esp-sr's own packer (model/pack_model.py, `pack_models`) from the layout esp-sr's model/movemodel.py
produces for target esp32s31 (`wn10_data_p2` renamed to `wn10_data`, `_MODEL_INFO_p2` to `_MODEL_INFO_`).
The app loads it with `srmodel_host_init("/system/srmodels.bin")` (plan 01-15 board run 2: the loose files
under /srmodel/ were listed by `esp_srmodel_init` but WakeNet could not find their data).

What it does, in this order, and prints (the same numbers go to --report as JSON):
  1. rebuilds the product's own tree as an image the way the product build does (littlefs-python create:
     block size 4096, name max 255, 750 blocks) and compares the used blocks with the product's system.bin;
  2. tries the UNMODIFIED tree with one model, with the other, and with both: `fits` and `free_bytes`
     (or how far short it is);
  3. builds the spike image: the product tree minus the entries named by --drop (default: the two
     entries listed in DEFAULT_DROP) plus both models. It must fit with at least MIN_FREE_BLOCKS blocks spare.
     --models NAME (repeatable) packs only the named model(s) into that image instead of both.
     --out writes that image (exactly the partition size, never overwritten).

Nothing from the tree is deleted on disk: the tree is copied to a temporary directory first.
Exit 0 when the spike image fits, 1 when it does not (nothing is written), 2 on a refused argument.
The littlefs module (littlefs-python) is taken from the Python path, or from the venv the product
build leaves at .local/build/*/src/build-ci/littlefs_py_venv.
"""
import argparse
import glob
import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/common"))
import local_paths  # noqa: E402

FS_SIZE = 3000 * 1024          # the `system` partition: 3000K
BLOCK_SIZE = 4096
NAME_MAX = 255                 # --name-max of the product's littlefs-python call
MODELS = ("wn10_mosaico", "wn10_hiesp")
MODEL_TARGET = "esp32s31"
PACKED_NAME = "srmodels.bin"   # the packed file at the root of the SYSTEM image
ESP_SR_VERSION = "2.6.1"
MODEL_PIE = {"esp32s3": "p1", "esp32p4": "p2", "esp32s31": "p2"}   # as in esp-sr model/movemodel.py
MIN_FREE_BLOCKS = 4            # spare blocks the spike image must keep
# What the spike image leaves out of the product tree, the least that makes both models fit
# (the numbers are in the report): the Chinese UI font and one demo track. Neither is read by the
# spike app, by ESP-Iris or by Vibe Mode (README "What the spike image drops").
DEFAULT_DROP = ("fonts/NotoSansSC-Regular-sub.ttf", ".recovery/music/Canon.mp3")
PRODUCT_USED_BLOCKS = 729      # used_block_count of the product's system.bin, measured 2026-11-26


class Refused(Exception):
    pass


def load_littlefs():
    try:
        import littlefs
        return littlefs
    except ImportError:
        pass
    version = "%d.%d" % sys.version_info[:2]
    pattern = "%s/build/*/src/build-ci/littlefs_py_venv/lib/python%s/site-packages" % (local_paths.local_dir(), version)
    for site in sorted(glob.glob(pattern)):
        sys.path.append(site)
        try:
            import littlefs
            return littlefs
        except ImportError:
            sys.path.remove(site)
    raise Refused("the littlefs module (littlefs-python) is not importable: install it, or run a product build "
                  "(its littlefs_py_venv is searched under .local/build)")


def default_base_tree():
    return local_paths.local_dir() / "build/baseline-probe-a/src/build-ci/system_fs_image"


def find_esp_sr():
    local = local_paths.local_dir()
    for pattern in ("build/*/src/spikes/06-wakeword/app/managed_components/espressif__esp-sr",
                    "build/*/src/spikes/01-resolver/managed_components/espressif__esp-sr"):
        for path in sorted(local.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True):
            if esp_sr_version(path) == ESP_SR_VERSION:
                return path
    raise Refused("no esp-sr %s component found under .local/build; pass --esp-sr" % ESP_SR_VERSION)


def esp_sr_version(path):
    manifest = Path(path) / "idf_component.yml"
    if manifest.is_file():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip("'\"")
    return None


def load_packer(esp_sr):
    """esp-sr's model/pack_model.py, loaded from the component (no copy of its format here, no .pyc written)."""
    path = Path(esp_sr) / "model/pack_model.py"
    if not path.is_file():
        raise Refused("%s is missing: no esp-sr packer" % path)
    spec = importlib.util.spec_from_file_location("esp_sr_pack_model", path)
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module


def tree_bytes(path):
    return sum(p.stat().st_size for p in Path(path).rglob("*") if p.is_file())


def stage(base_tree, esp_sr, dest, models, drops=()):
    """Copy `base_tree` to `dest`, remove the `drops` (relative paths), add the `models` under srmodel/.

    Returns {"dropped": [{"path", "bytes"}], "models": {name: {"data_bytes", "info_bytes"}}, "packed_bytes"}.
    The per-model layout is the one esp-sr's model/movemodel.py makes for esp32s31 (copy_wn10_model); the
    models are then packed into `dest/srmodels.bin` by esp-sr's own pack_model.pack_models.
    """
    dest = Path(dest)
    shutil.copytree(base_tree, dest, symlinks=True)
    dropped = []
    for rel in drops:
        target = dest / rel
        if Path(rel).is_absolute() or ".." in Path(rel).parts or not target.exists():
            raise Refused("--drop %r is not an entry of the product tree" % rel)
        size = tree_bytes(target) if target.is_dir() else target.stat().st_size
        shutil.rmtree(target) if target.is_dir() else target.unlink()
        dropped.append({"path": rel, "bytes": size})
    staged = {}
    pie = MODEL_PIE[MODEL_TARGET]
    with tempfile.TemporaryDirectory(prefix="wake-pack-") as pack_dir:
        for name in models:
            source = Path(esp_sr) / "model/wakenet_model" / name
            data, info = source / ("wn10_data_%s" % pie), source / ("_MODEL_INFO_%s" % pie)
            if not (data.is_file() and info.is_file()):
                raise Refused("model %s has no %s build for %s in %s" % (name, pie, MODEL_TARGET, source))
            out = Path(pack_dir) / name
            out.mkdir(parents=True)
            shutil.copyfile(data, out / "wn10_data")
            shutil.copyfile(info, out / "_MODEL_INFO_")
            staged[name] = {"data_bytes": data.stat().st_size, "info_bytes": info.stat().st_size}
        packer = load_packer(esp_sr)
        packer.pack_models(model_path=pack_dir, out_file=PACKED_NAME)
        packed = Path(pack_dir) / PACKED_NAME
        shutil.copyfile(packed, dest / PACKED_NAME)
        packed_bytes = packed.stat().st_size
    return {"dropped": dropped, "models": staged, "packed_bytes": packed_bytes}


def _build(littlefs, tree, block_count):
    """Write `tree` into a fresh LittleFS the way `littlefs-python create` does (sorted walk). Returns the fs."""
    fs = littlefs.LittleFS(block_size=BLOCK_SIZE, block_count=block_count, name_max=NAME_MAX)
    root = Path(tree).absolute()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            fs.mkdir(rel)
        else:
            with fs.open(rel, "wb") as handle:
                handle.write(path.read_bytes())
    return fs


def measure(tree, fs_size=FS_SIZE):
    """Build the image of `tree` at `fs_size` bytes. Returns a dict; "image" holds the bytes when it fits.

    {"fits": bool, "used_blocks", "block_count", "free_blocks", "free_bytes", "tree_bytes"}; when it does
    not fit: "needed_blocks" (measured in a larger filesystem) and "short_by_bytes".
    """
    littlefs = load_littlefs()
    block_count = fs_size // BLOCK_SIZE
    result = {"tree_bytes": tree_bytes(tree), "block_count": block_count}
    try:
        fs = _build(littlefs, tree, block_count)
    except littlefs.errors.LittleFSError:
        big = _build(littlefs, tree, block_count * 2)
        needed = big.used_block_count
        result.update(fits=False, used_blocks=None, needed_blocks=needed, free_blocks=block_count - needed,
                      free_bytes=(block_count - needed) * BLOCK_SIZE,
                      short_by_bytes=(needed - block_count) * BLOCK_SIZE)
        return result
    used = fs.used_block_count
    result.update(fits=True, used_blocks=used, free_blocks=block_count - used,
                  free_bytes=(block_count - used) * BLOCK_SIZE, image=bytes(fs.context.buffer))
    return result


def _public(result):
    return {k: v for k, v in result.items() if k != "image"}


def _say(label, result):
    if result["fits"]:
        print("%-44s fits=yes free_bytes=%d (free_blocks=%d of %d)"
              % (label, result["free_bytes"], result["free_blocks"], result["block_count"]))
    else:
        print("%-44s fits=no  free_bytes=%d (short by %d bytes; needs %d of %d blocks)"
              % (label, result["free_bytes"], result["short_by_bytes"], result["needed_blocks"], result["block_count"]))


def run(args):
    base = Path(args.base_tree) if args.base_tree else default_base_tree()
    if not base.is_dir():
        raise Refused("the product tree %s does not exist (build the product first)" % base)
    esp_sr = Path(args.esp_sr) if args.esp_sr else find_esp_sr()
    if esp_sr_version(esp_sr) != ESP_SR_VERSION:
        raise Refused("%s is not esp-sr %s" % (esp_sr, ESP_SR_VERSION))
    drops = tuple(args.drop) if args.drop else DEFAULT_DROP
    image_models = tuple(m for m in MODELS if m in (args.models or MODELS))
    littlefs = load_littlefs()
    report = {"schema": "wake-system-image/1", "fs_size": FS_SIZE, "block_size": BLOCK_SIZE, "name_max": NAME_MAX,
              "littlefs_python": littlefs.__version__, "esp_sr": ESP_SR_VERSION, "model_target": MODEL_TARGET}

    print("system partition: %d bytes = %d blocks of %d" % (FS_SIZE, FS_SIZE // BLOCK_SIZE, BLOCK_SIZE))
    base_result = measure(base)
    _say("product tree alone", base_result)
    report["product_tree"] = _public(base_result)
    report["product_tree"]["used_blocks_in_product_system_bin"] = PRODUCT_USED_BLOCKS
    report["product_tree"]["matches_product_system_bin"] = base_result.get("used_blocks") == PRODUCT_USED_BLOCKS

    with tempfile.TemporaryDirectory(prefix="wake-image-") as tmp:
        report["unmodified_tree"] = {}
        for label, names in (("wn10_mosaico", ("wn10_mosaico",)), ("wn10_hiesp", ("wn10_hiesp",)),
                             ("both", MODELS)):
            tree = Path(tmp) / ("unmodified-" + label)
            staged = stage(base, esp_sr, tree, names)
            result = measure(tree)
            _say("unmodified tree + %s" % label, result)
            entry = _public(result)
            entry["model_bytes"] = {n: v["data_bytes"] + v["info_bytes"] for n, v in staged["models"].items()}
            report["unmodified_tree"][label] = entry

        report["spike_tree"] = {"drop": []}
        spike = None
        for label, names in (("wn10_mosaico", ("wn10_mosaico",)), ("wn10_hiesp", ("wn10_hiesp",)),
                             ("both", MODELS)):
            tree = Path(tmp) / ("spike-" + label)
            staged = stage(base, esp_sr, tree, names, drops)
            result = measure(tree)
            _say("spike tree + %s" % label, result)
            report["spike_tree"]["drop"] = staged["dropped"]
            report["spike_tree"][label] = _public(result)
            if names == image_models:
                spike = result
        print("dropped from the product tree: %s"
              % ", ".join("%s (%d bytes)" % (d["path"], d["bytes"]) for d in report["spike_tree"]["drop"]))

    ok = bool(spike and spike["fits"] and spike["free_blocks"] >= MIN_FREE_BLOCKS)
    report["spike_image_ok"] = ok
    if ok and args.out:
        out = Path(args.out)
        if out.exists():
            raise Refused("%s exists; this script never overwrites" % out)
        image = spike["image"].ljust(FS_SIZE, b"\xff")
        if len(image) != FS_SIZE:
            raise Refused("the image is %d bytes, the partition is %d" % (len(image), FS_SIZE))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(image)
        report["image"] = {"file": out.name, "bytes": len(image), "sha256": hashlib.sha256(image).hexdigest()}
        print("wrote %s (%d bytes, sha256 %s)" % (out, len(image), report["image"]["sha256"]))
    if not ok:
        print("the spike image does not fit with %d spare blocks: nothing written" % MIN_FREE_BLOCKS, file=sys.stderr)
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print("report: %s" % args.report)
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-tree", help="the product's system_fs_image directory (default: baseline-probe-a)")
    parser.add_argument("--esp-sr", help="the espressif__esp-sr 2.6.1 component directory (default: found under .local/build)")
    parser.add_argument("--drop", action="append", metavar="REL", help="entry of the product tree to leave out (repeatable)")
    parser.add_argument("--models", action="append", choices=MODELS, metavar="NAME",
                        help="pack only this model into the spike image (repeatable; default: both)")
    parser.add_argument("--out", help="write the spike image here (3072000 bytes, never overwritten)")
    parser.add_argument("--report", help="write the numbers here as JSON")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Refused as error:
        print("make_system_image: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
