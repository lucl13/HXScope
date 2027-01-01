# Native HX-MS kernels

HXScope loads a platform library from `backend/hxscope/_native/` using a versioned C ABI. Rust controls profile calibration, peak selection, Gaussian model refinement and unimodal binomial and beta-binomial optimization. The host NumPy and SciPy provide vector math, convolution, NNLS, log gamma and linear algebra. The reference, bimodal, centroid and NNLS envelope modes retain their existing dispatch.

## Run from source

Install a current stable Rust toolchain on the build machine. From the repository root, run the following commands in the backend development environment.

```sh
python backend/native/build.py
cd backend
python -m pytest tests/test_native.py tests/test_profile_percentiles.py
```

Restart the backend after replacing a library. Use `GET /api/health` to inspect `native.deconvolution` and `native.unimodal`. These flags describe available kernels. Individual calls may still use the Python path. Set `HXSCOPE_DISABLE_NATIVE=1` before launch to force Python for comparisons. Set `HXSCOPE_REQUIRE_NATIVE=1` when running the parity tests to fail on missing acceleration.

A missing or incompatible shared library leaves both Python kernels available. An unsupported SciPy gamma signature disables native fitting independently. Unsupported dimensions, input types and ambiguous tied peaks use the reference implementation. Solver exceptions propagate to the caller.

## Build a release

The reusable `native.yml` workflow builds each target separately and runs parity tests before uploading the four libraries. Desktop and wheel jobs download all four artifacts from that same workflow run. To package locally, extract the contents of the four matching `kernels-*` artifacts into `backend/hxscope/_native/`. Use binaries from the same revision as the Python bridge.

| Library | Local desktop | Automatic SSH | Wheel tag |
| --- | --- | --- | --- |
| Darwin-arm64.dylib | macOS ARM64 | macOS ARM64 | macosx_11_0_arm64 |
| Linux-x86_64.so | Linux x64 | Linux x64 | manylinux_2_17_x86_64 |
| Linux-aarch64.so | — | Linux ARM64 | manylinux_2_17_aarch64 |
| Windows-AMD64.dll | Windows x64 | — | win_amd64 |

Linux release builds require Zig 0.14.1 for the glibc 2.17 target. On a Linux build host, install `ziglang==0.14.1` into the active Python environment and run `python backend/native/build.py --linker "$PWD/backend/native/zig-linker.sh"`. The default Windows build uses MSVC. Cross-builds can select a target and linker explicitly. The `--mingw` switch selects the GNU Windows target.

Run `./scripts/build_wheel.sh --platforms --verify` to build four native wheels and a portable fallback, inspect their contents and test the host wheel. Without `--platforms`, the script builds the portable wheel alone. Each desktop installer includes its local library and the three supported remote libraries. The automatic SSH installer selects the remote architecture and verifies the library bytes together with the Python sources. Custom and attached SSH sessions use the backend installed by the server owner.

Keep the Rust and Python ABI versions in sync. Bump both when changing a callback, buffer layout or exported signature. The native code assumes 41 profile points, 64-bit indices and synchronous callbacks. Re-run parity tests after changes to either backend.
