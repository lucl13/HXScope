set -eu
umask 077
root="$HOME/.hxscope-server/python"
mkdir -p "$root"
echo "HXSCOPE_PLATFORM $(uname -s)-$(uname -m)"
read -r version
runtime="$root/$version"
probe='from fastapi import FastAPI, UploadFile
from uvicorn import Server
from numpy import array
from scipy.signal import find_peaks
from pandas import DataFrame
from openpyxl import load_workbook
from psims.controlled_vocabulary import obo_cache
from lxml.etree import parse
from pyteomics.mzml import MzML
import opentfraw, opentimstdf, openaraw, zstandard'
if [ ! -x "$runtime/bin/python3.12" ] || ! "$runtime/bin/python3.12" -I -B -c "$probe" </dev/null 2>/dev/null; then
    tmp=$(mktemp -d "$root/.setup.XXXXXXXX")
    trap 'rm -r "$tmp"' EXIT
    echo HXSCOPE_RUNTIME
    read -r digest size
    head -c "$size" > "$tmp/python.tar.gz"
    if command -v sha256sum >/dev/null; then
        checksum=$(sha256sum < "$tmp/python.tar.gz")
    else
        checksum=$(shasum -a 256 < "$tmp/python.tar.gz")
    fi
    if [ "${checksum%% *}" != "$digest" ]; then
        echo "Failed to verify the HXScope runtime. Reconnect to retry." >&2
        exit 1
    fi
    echo HXSCOPE_UNPACK
    tar -xf "$tmp/python.tar.gz" -C "$tmp"
    if [ ! -d "$tmp/python" ]; then
        tar -xzf "$tmp"/*/cpython.tar.gz -C "$tmp"
        "$tmp/python/bin/python3.12" -I -B -m pip --isolated install --no-index --no-deps \
            --disable-pip-version-check --no-cache-dir --no-compile --quiet --root-user-action=ignore \
            --target "$tmp/python/lib/python3.12/site-packages" "$tmp"/*/*.whl >&2
    fi
    "$tmp/python/bin/python3.12" -I -B -c "$probe" </dev/null
    "$tmp/python/bin/python3.12" -I -B -c '
import fcntl, os, pathlib, subprocess, sys
stage, dest = map(pathlib.Path, sys.argv[1:3])
with open(dest.parent.parent / ".install-lock", "a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    if dest.exists():
        exe = dest / "bin/python3.12"
        try:
            if subprocess.run([exe, "-I", "-B", "-c", sys.argv[3]], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                sys.exit(0)
        except OSError:
            pass
        with open(dest / ".hxscope-use", "a") as active:
            fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
            dest.rename(stage.parent / "damaged")
    try:
        stage.rename(dest)
    except OSError:
        if (stage.parent / "damaged").exists():
            (stage.parent / "damaged").rename(dest)
        raise
' "$tmp/python" "$runtime" "$probe"
    rm -r "$tmp"
    trap - EXIT
fi
echo HXSCOPE_PYTHON
exec "$runtime/bin/python3.12" -I -B -u -c "$1"
