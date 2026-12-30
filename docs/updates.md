# Update architecture

SpaceTab uses two independent signatures:

| Check | Purpose |
| --- | --- |
| Application code signing | Keep the app's identity stable across builds and seal native code and resources. Persistent personal signing is not Apple Developer ID trust. |
| Sparkle Ed25519 signatures | Authenticate the update feed and ZIP before extraction. These use a separate key from app signing and browser storage. |

## Pipeline

1. **Planning** runs roughly every six hours. Each check resolves Cra's stable release and main branch to commits, reads the two engine pins as plain text, and verifies the arm64 asset URL and SHA-256 metadata. The engine tag can be marked as a prerelease. The digest binds the download to that asset. It cannot independently establish authorship. The controller never executes the upstream build script or merges upstream app code.
2. **Build and test in parallel.** One hosted Mac runs the model, native, migration, storage and update-signature tests. At the same time, a private Apple silicon worker compiles the same candidate against the pinned engine in a new directory. If the worker is unavailable or cannot start within about 100 seconds, a GitHub-hosted Mac builds the app. The controller checks each returned archive against the request, workflow revision, digests and release plan. A hosted Mac checks the bundle and tests isolated launch, quit and restore. A separate test identity verifies code-signing and Keychain continuity. Both branches must succeed before signing. Neither branch has a publishing token or an app or update signing key.
3. **Sign.** A separate standard GitHub-hosted Intel Mac validates the artifact bundle identifier, version, feed URL, update key and ZIP paths. It imports the pinned app-signing identity into a temporary Keychain and signs nested code from the inside out, then verifies strictly. It never launches the browser or compiles the application. Independent signing lets the workflow request a different type of Mac while keeping the Apple silicon target.
4. **Notarize, when configured:** Developer ID mode additionally requires Apple notarization, ticket stapling and Gatekeeper assessment. Personal mode never claims notarization.
5. **Verify signed app.** On a fresh GitHub-hosted Apple silicon Mac without app or update signing credentials or release-write permission, verify the certificate, require an arm64 executable and run isolated launch, quit, restore and browser origin, profile and TLS checks.
6. **Publish:** sign the final ZIP and appcast with the dedicated Sparkle key, upload a draft, promote the tested source, then make the release public. A failed prerequisite stops publication. After publication, send the already-public signed appcast to the release-signal service.
7. **Install**. The release manifest must enable automatic checks and default to manual installation. SpaceTab verifies updates and prepares a local app/profile snapshot. The profile snapshot is refreshed on clean Chromium shutdown. Users who opt into downloads and installation on quit can still choose to restart immediately. SpaceTab does not start an idle restart timer.

Source changes, engine changes and signing-policy changes trigger a build. Documentation
changes alone do not. A successful unchanged run skips the macOS build and publication.
The displayed release version is generated from the maintenance run number; gaps are normal.

The build checks Sparkle's actual signature tool with disposable keys and tampered archives
and feeds. Signing imports the persistent identity only after bounded ZIP validation,
extraction and native-binary inspection. External tools do not inherit Actions credentials.
Release entitlements retain Chromium's JIT requirements but disable DYLD environment injection.

The build checks the downloaded SHA-256. Archive checks compare the packaged
engine manifest and framework version with the plan. The controller compares
[active Mac releases](https://developer.chrome.com/docs/web-platform/versionhistory/reference)
against the [Chrome desktop security bulletins](https://chromereleases.googleblog.com/).
The 10% rollout threshold is a SpaceTab policy. Ended and zero-share rows are
ignored. Smaller active rollouts are informational. A regular Mac desktop post
with CVEs can trigger action even below this threshold.

The main branch can supply a newer Chromium build before a stable Cra release
when both histories can be read and the build matches the newest security
version explicitly listed for Mac. An extra framework revision alone does not
qualify through this path. Stable updates remain eligible through their original
path. A lagging stable pin cannot undo a newer verified engine. A backport
outside these rules needs manual review. No version check proves coverage of
every fix. Incomplete metadata or an outstanding gap is reported separately
from the publication result. A missing compatible framework still requires
waiting for upstream or building a separate engine.

An explicit GitHub Mac allocation error with zero executed steps permits up to
two retries on alternate standard images. The signing job tries
`macos-26-intel`, then `macos-26`, then `macos-15`. All jobs that run the
browser use Apple silicon throughout. When an accepted app
archive is already available, the controller waits one minute and rechecks the
failed job before resuming that stage with the same run's artifacts. When the
hosted build itself never started, it waits two minutes before requesting a
fresh plan. All three images can be affected by the same capacity shortage.
A source test job that never received a Mac can resume once its parallel app job
has passed. Failed tests, concurrent failures, cancellation by a user or a
signature error stop the retry.

A new main commit or a newer release run supersedes pending retries.
Rehearsals on the same revision have a separate queue and title. They never
promote source, sign an update feed, publish a release, send an update signal,
trigger release recovery or reset the maintenance clock.

- `check_only=true` stops before signing, even when both switches are set.
- `signed_rehearsal=true` with `check_only=false` also signs and verifies
  the app in the regular isolated jobs. The signed test artifact is retained
  for one day. Compare elapsed time from dispatch through the end of
  `verify-signed`. Count time spent on simultaneous jobs only once.

An hourly Linux workflow checks for missed runs. After 6 hours and 30 minutes
without a scheduled or dispatched check on main, it checks the queue again and
requests a regular maintenance run. Any pending run blocks recovery. The normal
build, verification and signing rules still apply. A separate job reports a run
pending for over two hours or a gap of over twelve hours without a native
scheduled run. A dispatched check cannot hide a missing schedule.

GitHub can delay both workflows. A maintainer can also run
`python3 scripts/recover_schedule.py --local` on macOS to check the public
workflow history using an existing GitHub CLI login. With `--apply` the fallback
requests an ordinary check after 7 hours and 30 minutes. This optional check
requires an awake, connected Mac and an active GitHub workflow. It does not
run on users' devices as part of the browser.

## Release events

Connected applications receive a small version/build hint from the dedicated Cloudflare
Worker. The service accepts only appcasts signed by the existing update key; it stores the
latest hint and rejects unsigned, modified and older announcements. A hint can request only
a normal Sparkle check: it supplies no installation command or download URL to the app.
Sparkle still verifies the signed feed and archive. No additional publishing secret is used.

The client sends no tabs, profile contents, cookies or device identifier. Cloudflare handles
the connection and its ordinary network metadata. Sleep/network loss triggers reconnection,
and the latest hint is delivered when it reconnects. A busy updater retains the pending hint;
checks are rate-limited and bounded retries cover a briefly stale GitHub feed. Periodic and
manual checks remain available if signal delivery fails. Event delivery is not guaranteed
within a particular number of seconds.

## Public release files

| File | Purpose |
| --- | --- |
| `SpaceTab.zip` | Application to move into Applications. |
| `Arc-Workshop.zip` | Compatibility download alias containing the same signed bytes as SpaceTab.zip. |
| `appcast.xml` | Signed update feed used by Sparkle. |
| `release.json` | Public app/build and engine metadata, including signing status for new releases. |
| `signing-status.json` | Signing mode, public certificate fingerprint and notarization status for new releases. |
| `SHA256SUMS.txt` | SHA-256 checksum for the ZIP. |

Checksums help detect a mismatched download; Sparkle's signature is the update-authentication
mechanism. The public certificate is in `signing/app-signing.cer`. Its fingerprint is pinned
in `signing.json`; it is public verification material, not a private key.

## Boundaries

- Compatible engine binaries come from upstream Cra. Missing binaries, merge conflicts and failed checks require a maintainer; the pipeline cannot resolve every future change itself.
- GitHub schedules can be delayed. Public repositories without activity for 60 days can have schedules disabled. The owner must re-enable **Browser maintenance** in Actions.
- Updates are not a promise of immediate Chromium security-patch delivery. Inspect the engine version in each release.
- Recovery snapshots are local and manual to restore. This is not a recurring off-device backup service.
- Changes to the signing identity need an explicit review and can cause another Keychain prompt. There is no silent fallback to ad-hoc signing.

See [signing setup](signing.md) and [GitHub's schedule policy](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows).

## Repository name and compatibility addresses

The public repository is `hyunchanwi/SpaceTab`. The original
`hyunchanwi/arc-workshop-updates` path remains the signed update delivery address:
GitHub redirects it to the same repository. The controller, relay and installed clients
keep that exact allowlisted address, so published signed feeds are not rewritten.
Do not create a new repository at the original path: that would remove its redirect.
The bundle ID, storage folders, Keychain service, certificates and update signing key
are independent of this display-name change and remain unchanged.
