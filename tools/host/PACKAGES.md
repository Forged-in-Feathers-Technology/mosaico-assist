# Package legitimacy sheet

> **Cooldown re-lock (plan 01-04, 2026-11-24).** At the user's instruction all three Python
> lock files were recompiled with `uv pip compile ... --exclude-newer 2026-11-10T00:00:00Z`, so
> every release is at least 14 days old. The direct requirements are now in
> `tools/host/requirements-board.in` and `tools/host/requirements-ha.in` (the container set
> compiles from `requirements.txt`). 17 pin entries (13 distinct packages) went down (table below), none went up, no package
> name appeared or disappeared, and `esptool` is 5.6.0 (was 5.7.0). Every pin's release date
> and the full hash set of every lock entry were compared with the PyPI JSON API for the
> exact release (68 distinct releases, 0 mismatches, none newer than the cutoff). Rows below
> are the post-re-lock values.
>
> | lock | package | before | after |
> | --- | --- | --- | --- |
> | container | certifi | 2026.11.20 | 2026.10.23 |
> | container | charset-normalizer | 3.5.3 | 3.5.2 |
> | container | filelock (py >= 3.11) | 4.3.1 | 4.2.10 |
> | container | markdown-it-py | 4.3.0 | 4.2.0 |
> | container | pydantic | 2.14.4 | 2.14.3 |
> | container | pydantic-core | 2.50.5 | 2.50.4 |
> | container | pydantic-settings (py >= 3.11) | 2.16.3 | 2.16.2 |
> | container | pyyaml | 6.0.4 | 6.0.3 |
> | board | esptool | 5.7.0 | 5.6.0 |
> | board | markdown-it-py | 4.3.0 | 4.2.0 |
> | board | pyyaml | 6.0.4 | 6.0.3 |
> | HA | httpcore2 | 2.16.2 | 2.16.0 |
> | HA | httpx2 | 2.16.2 | 2.16.0 |
> | HA | pydantic | 2.14.4 | 2.14.3 |
> | HA | pydantic-core | 2.50.5 | 2.50.4 |
> | HA | python-multipart | 0.0.34 | 0.0.33 |
> | HA | sse-starlette | 3.7.1 | 3.7.0 |
>
> esptool 5.6.0 source (PyPI sdist, sha256 checked, extracted into an empty directory,
> not executed) contains `esptool/targets/esp32s31.py` (`CHIP_NAME = "ESP32-S31"`,
> `IMAGE_CHIP_ID = 32`, bootloader offset 0x2000), the S31 stub `stub_flasher/*/esp32s31.json`,
> and every API `tools/board/session.py` uses with compatible signatures.

Everything this phase installs, in one place, for the two blocking human checkpoints in
plan 01-04 (host environments, npm). Written by plan 01-19 on 2026-11-24. **Nothing listed
here has been installed**: no virtual environment, no `node_modules`, no downloaded wheel
or tarball exists in the repository. The lock files were produced by `uv pip compile`,
which only resolves; hashes come from the PyPI index and were then compared one by one
with the PyPI JSON API (every hash in all three lock files appears among the digests of
that exact release, and every file of each release has a hash). That comparison used a
throwaway script that is not committed.

The seam verdicts are the ones recorded in `01-RESEARCH.md` ("Package Legitimacy Audit").
The seam rates a package SUS when its latest release is recent or its download count is
unknown; the research found every flagged package long established, but each stays flagged
until a human approves it. A package that research did not audit is marked ASSUMED.

Lock files and the command that installs each (run these only after approval):

| set | lock file | python floor | install command |
| --- | --- | --- | --- |
| container (firmware build) | `requirements.lock` | 3.10 | `python -m pip install --require-hashes --only-binary :all: -r requirements.lock` |
| board host environment | `tools/host/requirements-board.lock` | 3.11 | `python -m pip install --require-hashes --only-binary :all: --no-binary esptool -r tools/host/requirements-board.lock` |
| HA host environment | `tools/host/requirements-ha.lock` | 3.11 | `python -m pip install --require-hashes --only-binary :all: -r tools/host/requirements-ha.lock` |
| Ideas host set (section 6) | `tools/host/requirements-ideas.lock` | 3.11 | `python -m pip install --require-hashes --only-binary :all: -r tools/ci/requirements-iris.lock -r tools/host/requirements-ideas.lock` |

`--only-binary :all:` keeps pip from running any package's build code. The one exception is
`esptool` 5.6.0, which PyPI publishes only as a source archive (no wheel; 5.7.0 is also
sdist only); the board lock therefore needs `--no-binary esptool`, and installing it runs
esptool's build backend (setuptools) once. `uv pip compile` also had to read esptool's sdist
metadata to resolve it.
pytest is not locked: every test in this repository is stdlib `unittest`.

## 1. Container: firmware build

The container image and the pip set that `tools/ci/build_inside.sh` installs with
`--require-hashes`.

| name | version | registry URL | source repository | upload date | seam verdict | wheel or sdist | hash source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| espressif/idf (image, not a package) | `release-v6.2` | hub.docker.com/r/espressif/idf | not verified (Espressif Docker Hub organisation) | tag pushed 2026-11-15T20:54:57Z | not covered by the seam | image | digest `sha256:0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d`, read from the Docker Hub API by the research; the IDF commit inside is **not yet verified** (01-04) |

| name | version | registry URL | source repository | upload date | seam verdict | wheel or sdist | hash source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| esp-bmgr-assist | 0.8.4 | https://pypi.org/project/esp-bmgr-assist/0.8.4/ | github.com/espressif/esp-board-manager/tree/main/tools/esp_bmgr_assist | 2026-11-03 | ASSUMED (not audited by the seam) | wheel | uv index digests, 2 hashes, all in PyPI JSON |
| esp-gsp-tools | 0.1.2 | https://pypi.org/project/esp-gsp-tools/0.1.2/ | none listed on PyPI (author field: Espressif Systems) | 2026-10-10 | ASSUMED (not audited by the seam) | wheel | uv index digests, 2 hashes, all in PyPI JSON |
| idf-component-manager | 3.1.2 | https://pypi.org/project/idf-component-manager/3.1.2/ | github.com/espressif/idf-component-manager.git | 2026-09-02 | ASSUMED (not audited by the seam) | wheel | uv index digests, 2 hashes, all in PyPI JSON |
| pillow `; python_full_version < '3.11'` | 12.3.0 | https://pypi.org/project/pillow/12.3.0/ | python-pillow.github.io | 2026-07-01 | ASSUMED (not audited by the seam) | wheel | uv index digests, 87 hashes, all in PyPI JSON |
| pillow `; python_full_version >= '3.11'` | 13.0.0 | https://pypi.org/project/pillow/13.0.0/ | python-pillow.org | 2026-10-16 | ASSUMED (not audited by the seam) | wheel | uv index digests, 83 hashes, all in PyPI JSON |
| pyserial | 3.5 | https://pypi.org/project/pyserial/3.5/ | github.com/pyserial/pyserial | 2020-11-23 | SUS (unknown-downloads only) | wheel | uv index digests, 2 hashes, all in PyPI JSON |

esp-gsp-tools needs a human look before approval. PyPI lists no source repository for it,
and its PyPI summary reads "Resolve, verify, cache, and run pinned esp-gsp-tools releases",
which suggests the package downloads and runs further code during the build. The baseline
build keeps GSP on (Pitfall 5), so it runs. Inspect where it downloads from and whether it
verifies what it runs, then decide.

### 1b. Container: vendor Iris packaging set (added in plan 01-04, user decision 2026-11-24)

`tools/package_irisfw.py` runs the vendor's `esp_iris.py bundle build`, which imports the
whole Iris gateway and needs the vendor tool's runtime packages. They are the exact versions
of `third-party/esp-mosaico-utils/ESP-Iris/components/esp_iris/tools/requirements.lock` for
Python >= 3.11 (the vendor file has no hashes; `async-timeout` is only for Python < 3.11 and is
not included). They are locked with hashes in `tools/ci/requirements-iris.lock` (compiled from
`tools/ci/requirements-iris.in` with `--exclude-newer 2026-11-10T00:00:00Z`: all 16 releases are
older than that, newest idna 3.19 of 2026-08-18 and zeroconf 0.151.3 of 2026-08-30; the lock hash
set of every package equals the PyPI digest set of that release; no other package name appeared)
and installed by `tools/ci/package_iris.sh` with
`pip install --require-hashes --only-binary :all: --no-deps --target /tmp/ma-iris-deps -r ...`.
Only the packaging step has that directory on `PYTHONPATH`; before and after it, the build
environment is snapshotted and must be identical, and none of the 16 packages may resolve into
the directory in the build's own view (`tools/ci/iris_isolation.py`). Within the packaging step the
vendor pins win by design (cryptography 46.0.7, idna 3.19, pycparser 3.0 shadow the build set's
50.0.2, 3.20, 3.12). All wheels, no sdist.

| name | version | upload date | wheel or sdist | differs from the build set |
| --- | --- | --- | --- | --- |
| aiohappyeyeballs | 2.7.1 | 2026-07-01 | wheel | new name |
| aiohttp | 3.14.3 | 2026-07-23 | wheel | new name |
| aiosignal | 1.4.0 | 2025-07-03 | wheel | new name |
| attrs | 26.1.0 | 2026-03-19 | wheel | new name |
| cffi | 2.1.1 | 2026-08-03 | wheel | same version |
| cryptography | 46.0.7 | 2026-04-08 | wheel | build set has 50.0.2 |
| frozenlist | 1.8.0 | 2025-10-06 | wheel | new name |
| idna | 3.19 | 2026-08-18 | wheel | build set has 3.20 |
| ifaddr | 0.2.0 | 2022-06-15 | wheel | new name |
| multidict | 6.7.1 | 2026-01-26 | wheel | new name |
| propcache | 0.5.2 | 2026-05-08 | wheel | new name |
| pycparser | 3.0 | 2026-01-21 | wheel | build set has 3.12 |
| pyserial | 3.5 | 2020-11-23 | wheel | same version |
| typing-extensions | 4.16.0 | 2026-07-02 | wheel | same version |
| yarl | 1.24.5 | 2026-07-20 | wheel | new name |
| zeroconf | 0.151.3 | 2026-08-30 | wheel | new name |

IDF registry components (`esp-sr`, `mcp-c-sdk`, `esp_websocket_client`, ...) are not pip
packages and are not installed by this plan; they arrive with `dependencies.lock` from the
first build.

Transitive packages of `requirements.lock` (36 more, all hash-locked, none audited by the seam):

| name | version | marker | upload date | wheel or sdist |
| --- | --- | --- | --- | --- |
| annotated-types | 0.8.0 |  | 2026-07-23 | wheel |
| certifi | 2026.10.23 |  | 2026-10-23 | wheel |
| cffi | 2.1.1 | `platform_python_implementation != 'PyPy'` | 2026-08-03 | wheel |
| charset-normalizer | 3.5.2 |  | 2026-09-30 | wheel |
| click | 8.5.1 |  | 2026-11-06 | wheel |
| colorama | 0.4.6 | `sys_platform == 'win32'` | 2022-10-25 | wheel |
| cryptography | 50.0.2 |  | 2026-09-30 | wheel |
| esp-pylib | 1.2.1 |  | 2026-11-02 | wheel |
| filelock | 4.1.0 | `python_full_version < '3.11'` | 2026-10-09 | wheel |
| filelock | 4.2.10 | `python_full_version >= '3.11'` | 2026-11-09 | wheel |
| idna | 3.20 |  | 2026-09-17 | wheel |
| jsonref | 1.1.0 |  | 2023-01-16 | wheel |
| markdown-it-py | 4.2.0 |  | 2026-05-07 | wheel |
| mdurl | 0.1.2 |  | 2022-08-14 | wheel |
| pathvalidate | 3.3.1 |  | 2025-06-15 | wheel |
| psutil | 7.2.2 |  | 2026-01-28 | wheel |
| pycparser | 3.11 | `python_full_version < '3.11' and implementation_name != 'PyPy' and platform_python_implementation != 'PyPy'` | 2026-10-09 | wheel |
| pycparser | 3.12 | `python_full_version >= '3.11' and implementation_name != 'PyPy' and platform_python_implementation != 'PyPy'` | 2026-10-22 | wheel |
| pydantic | 2.14.3 |  | 2026-11-05 | wheel |
| pydantic-core | 2.50.4 |  | 2026-11-05 | wheel |
| pydantic-settings | 2.15.0 | `python_full_version < '3.11'` | 2026-08-07 | wheel |
| pydantic-settings | 2.16.2 | `python_full_version >= '3.11'` | 2026-10-28 | wheel |
| pygments | 2.21.0 |  | 2026-08-17 | wheel |
| pyparsing | 3.3.3 |  | 2026-09-20 | wheel |
| python-dotenv | 1.2.4 |  | 2026-10-01 | wheel |
| pyyaml | 6.0.3 |  | 2025-09-25 | wheel |
| requests | 2.34.2 |  | 2026-05-14 | wheel |
| requests-file | 3.0.1 |  | 2025-10-20 | wheel |
| requests-toolbelt | 1.0.0 |  | 2023-05-01 | wheel |
| rich | 15.0.0 |  | 2026-04-12 | wheel |
| rich-click | 1.9.9 |  | 2026-09-05 | wheel |
| ruamel-yaml | 0.19.1 |  | 2026-01-02 | wheel |
| truststore | 0.10.5 |  | 2026-10-12 | wheel |
| typing-extensions | 4.16.0 |  | 2026-07-02 | wheel |
| typing-inspection | 0.4.5 |  | 2026-11-04 | wheel |
| urllib3 | 2.8.0 |  | 2026-09-15 | wheel |

## 2. Board host environment (flashing tool, isolated from section 3)

| name | version | registry URL | source repository | upload date | seam verdict | wheel or sdist | hash source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| esptool | 5.6.0 | https://pypi.org/project/esptool/5.6.0/ | github.com/espressif/esptool | 2026-10-15 | SUS (research rated 5.7.0 too-new; 5.6.0 is 40 days old on 2026-11-24) | sdist only | uv index digests, 1 hash, equal to the PyPI JSON sha256 of `esptool-5.6.0.tar.gz` (`86c7249e9cc3a824e032ede9ba20abad057a2c49e231418cc4f02b177bb36f42`) |
| pyserial | 3.5 | https://pypi.org/project/pyserial/3.5/ | github.com/pyserial/pyserial | 2020-11-23 | SUS (unknown-downloads only) | wheel | uv index digests, 2 hashes, all in PyPI JSON |

Transitive packages of `tools/host/requirements-board.lock`:

| name | version | marker | upload date | wheel or sdist |
| --- | --- | --- | --- | --- |
| cffi | 2.1.1 | `platform_python_implementation != 'PyPy'` | 2026-08-03 | wheel |
| click | 8.5.1 |  | 2026-11-06 | wheel |
| colorama | 0.4.6 | `sys_platform == 'win32'` | 2022-10-25 | wheel |
| cryptography | 50.0.2 |  | 2026-09-30 | wheel |
| esp-pylib | 1.2.1 |  | 2026-11-02 | wheel |
| intelhex | 2.3.0 |  | 2020-10-20 | wheel |
| markdown-it-py | 4.2.0 |  | 2026-05-07 | wheel |
| mdurl | 0.1.2 |  | 2022-08-14 | wheel |
| pycparser | 3.12 | `implementation_name != 'PyPy' and platform_python_implementation != 'PyPy'` | 2026-10-22 | wheel |
| pygments | 2.21.0 |  | 2026-08-17 | wheel |
| pyyaml | 6.0.3 |  | 2025-09-25 | wheel |
| reedsolo | 1.7.0 |  | 2023-01-17 | wheel |
| rich | 15.0.0 |  | 2026-04-12 | wheel |
| rich-click | 1.9.9 |  | 2026-09-05 | wheel |
| websockets | 17.4 |  | 2026-10-30 | wheel |

## 3. Home Assistant host environment (capture and Wyoming spikes)

| name | version | registry URL | source repository | upload date | seam verdict | wheel or sdist | hash source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| mcp | 2.3.0 | https://pypi.org/project/mcp/2.3.0/ | modelcontextprotocol.io | 2026-10-02 | SUS (unknown-downloads) | wheel | uv index digests, 2 hashes, all in PyPI JSON |
| websockets | 17.4 | https://pypi.org/project/websockets/17.4/ | github.com/python-websockets/websockets | 2026-10-30 | SUS (too-new, unknown-downloads) | wheel | uv index digests, 154 hashes, all in PyPI JSON |
| wyoming | 1.10.2 | https://pypi.org/project/wyoming/1.10.2/ | github.com/OHF-voice/wyoming | 2026-08-27 | SUS (too-new, unknown-downloads) | wheel | uv index digests, 2 hashes, all in PyPI JSON |
| zeroconf | 0.154.0 | https://pypi.org/project/zeroconf/0.154.0/ | github.com/python-zeroconf/python-zeroconf (from PyPI metadata; the seam found none) | 2026-11-06 | SUS (too-new, unknown-downloads, no-repository) | wheel | uv index digests, 71 hashes, all in PyPI JSON |

`mcp` 2.3.0 is the same pin as Home Assistant's own `mcp_server` manifest; `wyoming`
1.10.2 is HA's pin (PyPI latest is 1.11.0).

Transitive packages of `tools/host/requirements-ha.lock`:

| name | version | marker | upload date | wheel or sdist |
| --- | --- | --- | --- | --- |
| annotated-types | 0.8.0 |  | 2026-07-23 | wheel |
| anyio | 4.16.0 |  | 2026-11-01 | wheel |
| attrs | 26.1.0 |  | 2026-03-19 | wheel |
| cffi | 2.1.1 | `platform_python_implementation != 'PyPy'` | 2026-08-03 | wheel |
| click | 8.5.1 | `sys_platform != 'emscripten'` | 2026-11-06 | wheel |
| cryptography | 50.0.2 |  | 2026-09-30 | wheel |
| h11 | 0.16.0 | `sys_platform != 'emscripten'` | 2025-04-24 | wheel |
| httpcore2 | 2.16.0 | `sys_platform != 'emscripten'` | 2026-10-21 | wheel |
| httpx2 | 2.16.0 |  | 2026-10-21 | wheel |
| httpx2-jsfetch | 1.0 | `python_full_version >= '3.12' and sys_platform == 'emscripten'` | 2026-08-07 | wheel |
| idna | 3.20 |  | 2026-09-17 | wheel |
| ifaddr | 0.2.0 |  | 2022-06-15 | wheel |
| jsonschema | 4.26.0 |  | 2026-01-07 | wheel |
| jsonschema-specifications | 2025.9.1 |  | 2025-09-08 | wheel |
| mcp-types | 2.3.0 |  | 2026-10-02 | wheel |
| opentelemetry-api | 1.45.2 |  | 2026-10-29 | wheel |
| pycparser | 3.12 | `implementation_name != 'PyPy' and platform_python_implementation != 'PyPy'` | 2026-10-22 | wheel |
| pydantic | 2.14.3 |  | 2026-11-05 | wheel |
| pydantic-core | 2.50.4 |  | 2026-11-05 | wheel |
| pyjwt | 2.15.1 |  | 2026-09-28 | wheel |
| python-multipart | 0.0.33 |  | 2026-10-31 | wheel |
| pywin32 | 312 | `sys_platform == 'win32'` | 2026-06-04 | wheel |
| referencing | 0.37.0 |  | 2025-10-13 | wheel |
| rpds-py | 2026.9.1 |  | 2026-10-04 | wheel |
| sse-starlette | 3.7.0 |  | 2026-11-07 | wheel |
| starlette | 1.10.0 |  | 2026-10-24 | wheel |
| truststore | 0.10.5 | `sys_platform != 'emscripten'` | 2026-10-12 | wheel |
| typing-extensions | 4.16.0 |  | 2026-07-02 | wheel |
| typing-inspection | 0.4.5 |  | 2026-11-04 | wheel |
| uvicorn | 0.54.0 | `sys_platform != 'emscripten'` | 2026-09-25 | wheel |

## 4. npm (web-flasher spike, installed in 01-04 after approval)

Read with `npm view` (read-only) on 2026-11-24. Registry: https://registry.npmjs.org/.

| name | version | registry URL | source repository | published | seam verdict | `dist.integrity` | lifecycle scripts that run on install |
| --- | --- | --- | --- | --- | --- | --- | --- |
| esp-web-tools | 10.5.2 | https://www.npmjs.com/package/esp-web-tools/v/10.5.2 | github.com/esphome/esp-web-tools | 2026-11-12T18:14:25Z | SUS (too-new: 10.5.2 on 2026-11-12) | `sha512-i5qsHv1bnrb/9gmKEN7qIaDTMOMy6OctrgFVXStrU2s79erY2Z7IKydveNk0eDhQTarfwyR4eXspOUIF6kYawg==` | none (`prepublishOnly` runs only when the maintainers publish) |
| esptool-js | 0.7.1 | https://www.npmjs.com/package/esptool-js/v/0.7.1 | github.com/espressif/esptool-js | 2026-11-02T08:23:15Z | SUS (too-new: 0.7.1 on 2026-11-02) | `sha512-vw1isT5ROHgpRmMG3y6B81dceeZ7O1WhF1x05qFbAlH8N0N/pOQqODzJLA+36lCbOXCw06iA4CWctyrQQ7VeSA==` | none from the registry tarball (`prepare` = `npm run build` runs only for git or local installs, `prepublishOnly` only at publish) |

Version conflict, resolved: SUMMARY and STACK mention esp-web-tools 10.5.3, and research
says 10.5.2. `npm view esp-web-tools` on 2026-11-24 returned `dist-tags.latest` = 10.5.2,
published 2026-11-12T18:14:25Z, and the version list ends at 10.5.2: **no 10.5.3 has been
published**. Decision: pin **10.5.2**, with esptool-js 0.7.1 (`dist-tags.latest` = 0.7.1,
published 2026-11-02; 0.7.0 is 2026-09-21).

Direct dependencies (ranges as published; newest version satisfying the range today, from
`npm view`; `dist.integrity` in the install's `package-lock.json` is what 01-04 must check):

| depends | range | newest satisfying today | `dist.integrity` | install-time scripts |
| --- | --- | --- | --- | --- |
| esp-web-tools -> lit | ^3.2.1 | 3.3.3 | `sha512-fycuvZg/hkpozL00lm1pEJH5nN/lr9ZXd6mJI2HSN4+Bzc+LDNdEApJ6HFbPkdFNHLvOplIIuJvxkS4XUxqirw==` | none reported |
| esp-web-tools -> tslib | ^2.8.1 | 2.9.1 | `sha512-a4Ux9VKuIMHsOS7ENbEq6hK2ZGYIT27Rtl0E4eD9KqwxhKiQeMZE/9xb3IdYwWaSOyIBQLExhQgXDTYoiCxnWA==` | none reported |
| esp-web-tools -> esptool-js | ^0.7.0 | 0.7.1 | see above | none from the registry |
| esp-web-tools -> @material/web | ^2.5.0 | 2.5.0 | `sha512-x2Uovyq8E/Zc1xHXd9s1eBMXF5pMHVAt70pISKd0fL3Ajj4L6zQaQUY/awcfR2RDAMKXC7i4+vr0arv1YaOR/g==` | none reported |
| esp-web-tools -> @improv-wifi/serial-sdk | 3.0.0 | 3.0.0 | `sha512-XU3ferx91w97AgW6K9wCXtBlg3N4umzZEKYhumdiNMzwZy9YqDOQH/QcinpJ3p34ykrft6EQTykfAs+uDPzjgw==` | none reported |
| esptool-js -> pako | ^2.1.0 | 2.2.0 | `sha512-zJq6RP/5q+TO2OpFV3FHzlPnFjmkb7Nc99a5SNjJE+uu/PkpChs+NIZSSzbBoD+6kjiISXjfYdwj1ZRQ81dz/w==` | none reported |
| esptool-js -> atob-lite | ^2.0.0 | 2.0.0 | `sha512-LEeSAWeh2Gfa2FtlQE1shxQ8zi5F9GHarrGKz08TMdODD5T4eH6BMsvtnhbWZ+XQn+Gb6om/917ucvRu7l7ukw==` | none reported |

Second-level dependencies (`lit-html`, `lit-element`, `@lit/reactive-element`, `@lit/context`)
are ranges that npm resolves at install time and are not listed here. The npm install in
01-04 must use a committed `package-lock.json` (`npm ci`) and `--ignore-scripts`, and the
reviewer should read the resolved tree before the first install.

## 5. Vendor Iris host lock (not ours, not hashed)

`third-party/esp-mosaico-utils/ESP-Iris/components/esp_iris/tools/requirements.lock` (30
lines, versions pinned, **no hashes**). The vendor tool `mosaico.py` (function
`ensure_iris_tools` in `mosaico-tools/tools/mosaico_cli/gateway.py`) creates a virtual
environment and runs `pip install --requirement` on that file by itself the first time a
Gateway is started, without `--require-hashes`. This plan does not change it (it is
pinned upstream code, see `UPSTREAM.md`). Treat the first `mosaico.py iris ...` call as a
package install and approve it as such.

| name | version for Python >= 3.10 |
| --- | --- |
| aiohappyeyeballs | 2.7.1 |
| aiohttp | 3.14.3 |
| aiosignal | 1.4.0 |
| async-timeout | 5.0.1 (only Python < 3.11) |
| attrs | 26.1.0 |
| cffi | 2.1.1 |
| cryptography | 46.0.7 |
| frozenlist | 1.8.0 |
| idna | 3.19 |
| ifaddr | 0.2.0 |
| multidict | 6.7.1 |
| propcache | 0.5.2 |
| pycparser | 3.0 |
| pyserial | 3.5 |
| typing_extensions | 4.16.0 |
| yarl | 1.24.5 |
| zeroconf | 0.151.3 |

The file also carries older versions for Python < 3.10 (aiohttp 3.10.11, zeroconf 0.136.2 and others).

## 6. Ideas host environment (plan 05-14)

Approved by the user on 2026-12-01 (plan 05-14 Task 2). Compiled with `uv pip compile tools/host/requirements-ideas.in -c tools/ci/requirements-iris.lock --exclude-newer 2026-11-10T00:00:00Z --python-version 3.11 --generate-hashes --only-binary :all:`; every hash was compared with the digests of the exact PyPI release (all match). Used only by `mosaico.py project package` and `project validate` on the author's machine, into `.local/venv-ideas` together with `tools/ci/requirements-iris.lock`; never in CI, never to upload. The system library `libraqm >= 0.9` comes from the distribution.

Install command: `python -m pip install --require-hashes --only-binary :all: -r tools/ci/requirements-iris.lock -r tools/host/requirements-ideas.lock`

| name | version | registry URL | source repository | upload date | seam verdict | wheel or sdist | hash source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| freetype-py | 2.5.1 | https://pypi.org/project/freetype-py/2.5.1/ | https://github.com/rougier/freetype-py | 2024-08-29 | SUS (unknown-downloads); new to this repository | wheel | uv index digests, all in PyPI JSON |
| pillow | 11.3.0 | https://pypi.org/project/pillow/11.3.0/ | https://github.com/python-pillow/Pillow/releases | 2025-07-01 | SUS (unknown-downloads); upstream pins `<12`, so older than the container lock's Pillow | wheel | uv index digests, all in PyPI JSON |
| jsonschema | 4.26.0 | https://pypi.org/project/jsonschema/4.26.0/ | https://github.com/python-jsonschema/jsonschema/blob/main/CHANGELOG.rst | 2026-01-07 | SUS (unknown-downloads); same version in the HA lock | wheel | uv index digests, all in PyPI JSON |
| jsonschema-specifications | 2025.9.1 | https://pypi.org/project/jsonschema-specifications/2025.9.1/ | https://github.com/sponsors/Julian | 2025-09-08 | dependency, not audited by the seam | wheel | uv index digests, all in PyPI JSON |
| referencing | 0.37.0 | https://pypi.org/project/referencing/0.37.0/ | https://github.com/sponsors/Julian | 2025-10-13 | dependency, not audited by the seam | wheel | uv index digests, all in PyPI JSON |
| rpds-py | 2026.9.1 | https://pypi.org/project/rpds-py/2026.9.1/ | https://github.com/sponsors/Julian | 2026-10-04 | dependency, not audited by the seam | wheel | uv index digests, all in PyPI JSON |
| attrs | 26.1.0 | https://pypi.org/project/attrs/26.1.0/ | https://github.com/sponsors/hynek | 2026-03-19 | dependency, not audited by the seam | wheel | uv index digests, all in PyPI JSON |
| markdown-it-py | 4.2.0 | https://pypi.org/project/markdown-it-py/4.2.0/ | https://github.com/executablebooks/markdown-it-py | 2026-05-07 | SUS (unknown-downloads); same version in the board lock | wheel | uv index digests, all in PyPI JSON |
| mdurl | 0.1.2 | https://pypi.org/project/mdurl/0.1.2/ | https://github.com/executablebooks/mdurl | 2022-08-14 | dependency, not audited by the seam | wheel | uv index digests, all in PyPI JSON |
| typing-extensions | 4.16.0 | https://pypi.org/project/typing-extensions/4.16.0/ | https://github.com/python/typing_extensions/issues | 2026-07-02 | dependency, not audited by the seam | wheel | uv index digests, all in PyPI JSON |

Approval line: approved by the user, 2026-12-01 ("approved").

After install, delete the wheel's bundled FreeType so freetype-py loads the system one: `rm .local/venv-ideas/lib/python3*/site-packages/freetype/libfreetype.so`. With the bundled copy, the system libraqm 0.10.4 / HarfBuzz 12 return garbage advances and `project package` fails with "Only horizontal text is supported" (found 2026-12-01).

## Approvals

All answers were given by the user on 2026-11-24 at the two blocking-human checkpoints of
plan 01-04 (relayed by the orchestrator). Nothing was refused.

| checkpoint | what was approved | lock file and hash set | answer |
| --- | --- | --- | --- |
| Task 1: container build set | `requirements.lock` (sections 1) | the post-cooldown lock of commit `7b67ea5`: 38 packages, every hash cross-checked with PyPI | approved with cooldown: re-lock so every package is at least 14 days old, keep hashes, report the diff, then install |
| Task 1: host board set | `tools/host/requirements-board.lock` (section 2), esptool 5.6.0 built from the sdist | same commit, 17 packages | approved with cooldown (as above); stop if it cannot resolve, if the guard's esptool API use differs or if ESP32-S31 support is missing: none of the three happened |
| Task 1: host HA set | `tools/host/requirements-ha.lock` (section 3) | same commit, 34 packages | approved with cooldown (as above) |
| Task 1: vendor Iris lock (section 5, unhashed) | the vendor CLI may install its own unhashed lock on first use | `third-party/.../esp_iris/tools/requirements.lock`, versions only | approved; the executor creates `.local/vendor-approved` |
| Task 1: reproducibility meaning (FND-02) | same inputs give the same `dependencies.lock`, partition table, flash parts, offsets and configuration; byte-identical binaries are measured and reported, not promised | n/a | "reproducible ok" |
| Task 1: gitleaks 8.30.1 binary | download and run locally with the checksum verified | n/a | "gitleaks local yes" |
| Follow-up: `.irisfw` packaging set (section 1b) | the vendor Iris runtime versions, hash-locked, installed into an isolated `--target` directory in the container, on `PYTHONPATH` for the packaging step only | `tools/ci/requirements-iris.lock`, 16 packages | approved (user, 2026-11-24, after the first build failed at `import aiohttp`) |
| Task 2: npm set | esp-web-tools 10.5.2 and esptool-js 0.7.1 with the listed dependencies (section 4), integrity-checked, install scripts disabled | `dist.integrity` values of section 4 | approved |
| Plan 04-01 Task 2: presence model set (component registry, for plan 04-19) | `espressif/human_face_detect` 0.5.2 with `espressif/esp-dl` 3.3.15 and `espressif/dl_fft` 0.8.0 (Espressif vendor namespace, spike 01 resolution) | resolved by the plan 04-19 `dependencies.lock`; nothing installed by 04-01 | approved by the user for plan 04-19, 2026-11-30 ("approved packages") |
| Plan 05-14 Task 2: Ideas host set (section 6) | 10 packages, wheels only, hash-locked, isolated venv under `.local` | `tools/host/requirements-ideas.lock`, 255 hash lines | approved by the user, 2026-12-01 ("approved") |

The approval covers the packages and hash sets listed here only. A later plan that adds a
package or changes a hash must come back to this sheet.

