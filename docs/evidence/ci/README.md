# CI evidence (plan 01-07)

Records of the first CI runs on the private repository Forged-in-Feathers-Technology/mosaico-assist: the first push, the first red run and its proven cause, the green run, and the planted-token proof. Values are run ids, short hashes and counts; no token, host or device identifier is recorded here.

## Approval record

planted_token_approval: C2 answered by the user on 2026-11-25 (recorded in the local approvals file of plan 01-04), verbatim: "pushed" / "allow phase-01 pushes" / "approve planted-token push". This line was written at 2026-11-25T16:49Z, before any planted commit was pushed.

## Repository and first push

- repository: Forged-in-Feathers-Technology/mosaico-assist, visibility PRIVATE, default branch main, created and first pushed by the user
- first push: one commit, audited_sha=3882ce2f56aa9fda33177ef37a6f6320ce5854db (after the author-email rewrite; the first audit, of 14dc128, was superseded). `git ls-remote origin refs/heads/main` equals it
- audit before the push: 0 of 21 planning objects in the pushed history; no path under `.planning/`, `.local/`, `.claude/`; gitleaks 8.30.1 run locally over the full history and the tree: 0 findings; no `.gitleaks-baseline.json` was needed or created
- gitleaks finding counts: history 0, tracked tree 0, in all three runs below; accepted findings: none

## Run 1: push to main at 3882ce2 (RED)

- run id 45657492298 (Actions tab of the repository, path actions/runs/45657492298), 2026-11-25 16:46Z to 17:01Z, conclusion **failure**
- Gates (48 s): success, including the gitleaks history and tree scan and the gitleaks planted-secret self-test
- Pinned build (14 min 6 s of the 90 minute limit): the container IDF commit equalled the pin (assumption A1 holds), the SPI2 patch check passed, `ninja all` completed, then `check_lock_unchanged` failed: `dependencies.lock` differed in one line, the project-level `manifest_hash` (3c94cfe6... committed, 4d6a1348... in CI). No component version moved.
- proven cause: the component manager writes the absolute path of the tree into `manifest_hash`, because the generated `components/gen_bmgr_codes/idf_component.yml` holds absolute `path:` entries. All local builds (`baseline-a`, `baseline-b` and the probe build with `ma_memprobe`) built at `/work` give 3c94cfe6...; a reconfigure of 3882ce2 in the pinned container mounted at `/__w/mosaico-assist/mosaico-assist`, the runner's checkout path, gives exactly 4d6a1348.... The lock needed no change. (A first guess, that the new component `ma_memprobe` had changed the hash, was wrong.)
- fix (commit 633d879, `fix(01-07)`): the CI build job copies its checkout, `.git` and submodules included, to `/work` and builds there; `tools/ci/build_inside.sh` exits 25 when the tree is not at `/work`; tests for both; no gate and not the lock was changed or disabled. See `docs/evidence/build/README.md` and `UPSTREAM.md`.

## Run 2: planted-token proof (draft pull request, throwaway branch)

- branch `gate-proof/planted-token`, one commit on top of 3882ce2 adding one file under `spikes/`: a synthetic JWT-shaped token generated at run time from random bytes (public HS256 header, random payload and signature), issued by nobody, valid nowhere, not stored anywhere else. Author: the noreply identity. Draft pull request #1.
- run id 45658246704 (Actions tab of the repository, path actions/runs/45658246704), 16:50Z to 16:51Z, event pull_request, conclusion **failure**
- failing job: Gates. **Failing step: "Evidence scrub (captured data and the lock)"** (`tools/ci/check_scrub.py`: file:2 `[jwt] matches the jwt rule`, value not printed). "Credential shapes in tracked files" and all gitleaks steps were skipped because an earlier step failed; the Pinned build job was skipped (it needs gates), so it used no minutes.
- planted_token_proof=rejected
- planted_token_failing_step=Evidence scrub (check_scrub); gitleaks did not run on the planted commit
- gitleaks_rejection_of_planted_commit=not_met_accepted_by_owner. The plan's wording names the gitleaks step; the gates job rejected the planted token, but at an earlier step, so that wording is not met. `spikes/**` is in the scrub's scope and the scrub has its own jwt, bearer and key rules, so a value planted under `spikes/` is always stopped there first. The gitleaks rules are proven by the "gitleaks planted-secret proof" step in every Gates run (generic-api-key, jwt and bearer header planted in a throwaway repository, all found). The owner was offered a second planted push (a value that passes the scrub and the credential-shape check, in a path outside `spikes/` and `docs/evidence/`) and instead answered on 2026-11-25, verbatim: "accept" (the planted-token proof as it stands; no second planted push). Success criterion 5 (SC5) is therefore **accepted on that basis, not met as literally worded**: the facts above stand unchanged (the gates job rejected the planted token at the evidence scrub step, gitleaks did not run on the planted commit). No second planted push was made.
- cleanup: pull request #1 closed, remote branch deleted, local clone removed; `git ls-remote --heads origin` showed only `main` afterwards. GitHub keeps the objects and the closed pull request's refs.

## Run 3: pull request #2, phase-01 at 633d879 (GREEN, first green run)

- run id 45662448886 (Actions tab of the repository, path actions/runs/45662448886), 2026-11-25 17:13Z to 17:25Z, event pull_request, conclusion **success**
- **This green run is on the phase-01 pull request commit 633d879 (merged with main), not on 3882ce2, the commit that was first pushed.** The acceptance wording "a successful CI run on the pushed commit" is therefore not met by the first push, which stays red (run 1); the fix is the difference between the two commits.
- Gates (45 s): all steps success. Pinned build (11 min 12 s): success, including the lock check at `/work`, with `dependencies.lock` equal to the committed one.
- container digest proven in CI (record `build-manifest.json` of the `build-records` artifact of this run): image_digest sha256:0e714292... (full value in `.github/workflows/ci.yml`), idf_commit 2b10d1278a547f5dc92efbe516144b4ae85f80cb equal to the pin, component manager 3.1.2, target esp32s31, project Mosaico-Claw 0.8.1.
- images built in CI (sha256 prefixes): app 14af55ba..., system a81e745b..., ui_apps 12d9c953..., partition table 07ec24c7..., irisfw af2146a9.... The partition table, otadata and ui_apps hashes equal the local builds recorded in `docs/evidence/build/reproducibility.json`. The app, bootloader and system hashes differ from those records: the app and the bootloader differ by build time stamps and, for the app, by the later source changes; the system image difference between CI and the local builds is **open and uninvestigated** (the content of `system.bin` was not compared; nothing here claims the two are equivalent).

## Run 4: pull request #2 at 26505a1, the commit that added this README (RED, flaky test)

- run id 45664949635 (path actions/runs/45664949635), 17:27Z, conclusion **failure**, Gates only (30 s), the build was skipped
- failing step: "Unit tests for the board safety wrapper": `test_a_good_bundle_is_staged_and_handed_to_the_vendor_cli` in `tools/board/test_guard.py`. The test helper built each bundle with `zipfile.writestr(name, data)`, which stamps the current time (2 s resolution), so two bundles built a second apart differ; the test hashed one bundle and compared with the staged copy of another. The same suite had passed on 633d879 and locally. Nothing in 26505a1 touched it (the only change was this README): a time-dependent test, an error of this phase's own test code.
- fix (commit a86ce36): the helper uses a fixed timestamp for every member; verified identical bytes across a 2.2 s gap and three consecutive passes of the suite. No gate was disabled or loosened.

## Run 5: pull request #2 at a86ce36 (GREEN)

- run id 45665399331 (path actions/runs/45665399331), 17:30Z to 17:43Z, conclusion **success**. Gates 49 s, Pinned build 12 min 14 s, both success; pull request #2 is open and mergeable, not merged (the owner merges). This is the latest green run on the phase-01 branch at the time of writing. The run that the commit adding this paragraph starts is not recorded here.

## Gates in CI

Unit tests (tools/ci, tools/board, HA guards, wake-word scorer), fork discipline, decision records (`--allow-pending`, still lenient), licence inventory, evidence scrub, credential shapes, checksum-verified gitleaks over history and tree, gitleaks planted-secret self-test; the pinned container build runs only after the gates pass. gitleaks finding counts: 0 and 0 in every run.

## Actions time used

Billed Linux minutes, each job rounded up: run 1 about 16 (Gates 1, build 15), run 2 about 1 (Gates 1, build skipped), run 3 about 13 (Gates 1, build 12), run 4 about 1 (Gates 1, build skipped), run 5 about 14 (Gates 1, build 13). About 45 of the 2000 a month of the free plan, before the run that the commit of this paragraph starts.

## Rule for the rest of the phase

Local commits go to the `phase-01` branch through a pull request merged with a merge commit (no squash, so upstream history stays intact). Nothing is pushed to main directly. Merging is done by the owner.
