# Troubleshooting

Everything below was hit while bringing the chart up; the fixes are built in, the symptoms are
listed so you recognise them.

## `web` / `worker` stay in `Init:0/1` for a long time

They wait for the `migrate` Job (`kubectl -n posthog logs job/<release>-migrate-<hash> -f`). A fresh
database takes 10–25 minutes; a [schema seed](../README.md#fast-first-start-schema-seed) brings
that down to seconds. If the Job itself is not running, check that ClickHouse and PostgreSQL are
ready: it needs both.

## PersonHog, ingestion processors or `plugins` restart right after an install or upgrade

These pods depend on one-shot work that runs next to them:

- `personhog-leader`, `personhog-writer` and `personhog-changelog-relay` need the changelog config
  that the `personhog-etcd-init` Job writes into etcd; the leader refuses to start without it.
- `plugins` needs the `cyclotron_node` database that the `cyclotron-node-migrate` Job creates and
  migrates (`kubectl -n posthog logs job/<release>-cyclotron-node-migrate-<hash>`). With an external
  PostgreSQL whose user may not create databases, create `cyclotron_node` yourself
  ([production.md § 2](production.md#2-postgresql-cloudnativepg)).
- `personhog-identity`, `personhog-leader` and the ingestion processors wait in the
  `personhog-tables-ready` init container until the migrate Job has created the persons tables.

A few restarts until the Jobs have finished are expected; each Job waits in its
`wait-for-dependencies` init container until etcd or PostgreSQL accept connections. A Job that
failed anyway (its datastore was unreachable for longer than `migrations.activeDeadlineSeconds`)
stays failed: delete it and sync again. The same applies when etcd lost its volume and with it the
seed: delete the finished `personhog-etcd-init-<hash>` Job and sync again to write it anew.

## Email stopped after upgrading to chart 0.4.0

PostHog reads the SMTP settings from the environment only since December 2026. Move them from the
instance settings page to `posthog.env` ([production.md § 5](production.md#email-and-other-instance-configuration)).

## `wait-for-migrations` init container OOMKilled

Since upstream's move to Django 6.1 (2026-10), `manage.py migrate --check` loads a migration graph
that no longer fits in 1 Gi. Chart 0.2.0 gives the init container a 2 Gi limit; raise it further
with `migrations.waitResources` if a later upstream needs more.

## Replay Vision, session summaries or video exports never run

Before 0.2.0 the chart ran one `temporal-django-worker` that polled one task queue, while PostHog
schedules these workflows on per-product queues (`replay-vision-task-queue`,
`session-replay-task-queue`, `video-export-task-queue`, …). 0.2.0 sets
`TEMPORAL_USE_SINGLE_TASK_QUEUE=true` on web, worker and temporal-django-worker and registers
PostHog's custom search attributes (`temporal-search-attributes` hook Job). It also creates PostHog's
Temporal schedules (`temporal-schedules` hook Job): upstream's `bin/migrate` skips that step on hobby
deploys, so before 0.2.0 no schedule existed. Without the Replay Vision reconciler, enabled scanners
never got a sweep schedule, and insight alerts, subscriptions and digests did not run either.

- Check the schedules with `temporal schedule list` (about 130 on a self-hosted instance, among
  them `replay-vision-scanner-reconciler-schedule`). Missing: look at the `temporal-schedules` Job's
  logs, or run `python manage.py schedule_temporal_workflows` once in a pod with
  temporal-django-worker's env. Not inside the running worker, though: a second Django process does
  not fit its memory limit.
- Scans stay "Running" and their child workflow `rasterize-recording` waits on
  `rasterization-task-queue`: the recording rasterizer is missing or crash-looping. See
  [rasterizer.md](rasterizer.md); `No usable sandbox!` in its log means the seccomp profile is
  missing. A running pod whose log ends in `"state":"FAILED"` lost Temporal under it; with
  `rasterizer.exitOnWorkerFailure` (default) it restarts on its own.
- The first sweep after enabling a scanner can start a hundred scans at once.
  `temporal-django-worker` runs at most 10 activities in parallel (`MAX_CONCURRENT_ACTIVITIES`).
  Raise it only together with the worker's memory limit (`services.temporal-django-worker.{env,resources}`).
- Workflows started before the upgrade stay on their old queue and never run. Terminate them with
  the Temporal CLI, for example
  `temporal workflow terminate --query 'TaskQueue="replay-vision-task-queue"' --reason "single queue since chart 0.2.0"`
  (run it where the CLI reaches `<release>-temporal:7233`).
- `Namespace default has no mapping defined for search attribute PostHogTeamId`: the hook Job did
  not run. Check `temporal.searchAttributes.enabled` and the Job's logs.
- Scans fail with `GatewayNotConfiguredError: AI_GATEWAY_URL and AI_GATEWAY_API_KEY must be
  configured`: Replay Vision reaches Gemini only through PostHog's AI gateway now, and
  `REPLAY_VISION_GEMINI_API_KEY` is no longer read. Enable `geminiGateway` with your Gemini key
  ([gemini-gateway.md](gemini-gateway.md)).
- Scans fail with `ExportedAsset ... produced empty video bytes`: temporal-django-worker reads the
  rendered video without object storage. 0.2.0 sets `OBJECT_STORAGE_ENABLED=true` there; check that
  no `services.temporal-django-worker.env` override turns it off.
- Self-hosted organizations are capped by `REPLAY_VISION_MONTHLY_CREDIT_QUOTA`, which defaults to the
  free plan's allocation (2,500 credits per month at the time of writing).

## `web` OOMKilled

Each granian worker is a full Django process (~700 MB). Defaults: `GRANIAN_WORKERS=2` with a 4 Gi
limit. Scale both together via `services.web.env` and `services.web.resources`. The celery worker
forks `WEB_CONCURRENCY` processes (default 2, 3 Gi limit).

## Something connects to `kafka:9092`, `db`, `clickhouse` although env says otherwise

PostHog's code carries the compose hostnames as defaults in places that env does not override.
The chart renders ExternalName Services with those names (`compatAliases.enabled`, default on),
which requires one release per namespace. If you disabled it, that is why.

## Ingest listener returns 404 for a path

By design: only SDK paths are forwarded on :8081. The list comes from upstream's Caddyfile plus
`router.ingest.webPaths`. If an SDK needs a new path after an upstream change, add it there and
open an issue.

## Trusted-header login (`authProxy`)

`web` logs one line per decision; `kubectl -n posthog logs deploy/<release>-web | grep auth_proxy`.

| Symptom | Cause |
|---|---|
| Rendering fails: `authProxy.enabled needs networkPolicy.enabled ...` | The login only renders with a NetworkPolicy that names who may reach the app listener (`networkPolicy.appIngressFrom`). |
| Rendering fails: `authProxy.enabled needs authProxy.image` | No overlay image is pinned for this chart version. Build one with `make overlay-build`, push it and set `authProxy.image`. |
| The login page appears although the proxy let you through | `web` saw no identity: the proxy does not send the email header (`authProxy.emailHeader`), the request did not pass the router's app listener, or router and `web` hold different secrets (restart both after rotating `AUTH_PROXY_SECRET`). |
| 403 `auth_proxy_no_access` | None of the user's groups maps to an existing organization. `auth_proxy_unknown_organizations` in the log names references that match no slug or ID; `auth_proxy_denied` means no group matched `authProxy.groups` at all. |
| 400 `auth_proxy_bad_headers` | An identity header arrived more than once, or the email header is not one address. The proxy appends to the client's headers instead of replacing them; `auth_proxy_rejected` in the log names the header. |
| 403 `password_login_disabled` | `authProxy.passwordLogin: false`. [Break-glass](auth-proxy.md#password-login-and-break-glass). |
| A membership given in the UI disappears | Groups are authoritative for member and admin; map a group instead. Owner is left alone. |
| Everyone who logs in loses their organizations or gets 403 | The proxy stopped sending the groups header, or sends other group names (renamed claim, dropped scope). Fix the proxy; the next login restores the memberships and reactivates the accounts. [Details](auth-proxy.md#when-the-proxy-stops-sending-groups). |
| A pod of the release gets an answer from `<release>-router:8080` | The network plugin does not enforce NetworkPolicy, and every pod can log in as anyone. Do not enable `authProxy` on that cluster ([check](auth-proxy.md#trust-model)). |
| `web` does not start: `ConfigError` | The login is enabled and misconfigured (empty secret, a header name used twice), or the overlay does not match the PostHog image. It refuses to start instead of serving without the login. |
| A pod of the release gets a timeout from `<release>-router:8080` | With `networkPolicy.enabled` the app listener accepts `appIngressFrom` only. In-cluster clients belong on the ingest listener (`:8081`). |

## Pod fails to start with `not a directory` or `Invalid value ... must not contain dots`

Both were chart bugs (nested subPath mounts into ConfigMap directories; volume names derived from
upstream paths). Fixed since 0.1.0; upgrade.

## Zookeeper: `/conf/zoo.cfg: Permission denied`

The zookeeper image writes its config at start, which needs root. The chart ships `zoo.cfg` from a
ConfigMap; if you overrode the mounts, keep that file.

## Caddy: `exec /usr/bin/caddy: operation not permitted`

The caddy binary carries `cap_net_bind_service` as a file capability with the effective bit;
dropping all capabilities makes exec fail. The router keeps `NET_BIND_SERVICE`.

## `setpriv: setresuid failed`

Upstream's `bin/docker-server` drops privileges with `setpriv`; in a pod that already runs
non-root that fails. The chart starts web through `files/chart/web/start.sh` (same script minus
that step). A generator test keeps it in sync with upstream.

## Error tracking: exceptions arrive but no issue appears

`cymbal` needs object storage for symbol sets and crashes without the bucket. Check
`cymbal-resolution` logs for `NoSuchBucket`; the bundled SeaweedFS waits for the bucket before
reporting ready, external S3 must have it created.

## Bundled SeaweedFS volume fills up with session replays

PostHog puts each recording under `session_recordings/<retention period>/`. The bundled store
keeps replays indefinitely by default. To expire **new writes** according to the project's
retention period, set both values and upgrade the chart.

```yaml
objectStorage:
  bundled:
    replayExpiry: true
    volumeSizeLimitMB: 1024
```

Check the project's retention period first. At 2 GB/day even 30 days of replays exceeds the
default 50 GiB claim. SeaweedFS reclaims a whole volume after its **last** write expires. Smaller
volumes fill sooner, but the limit of 1000 volumes still applies across all buckets. Enabling
expiry will not free a full disk or change old recordings. Increase the claim or review and
remove obsolete objects separately. Use the provider's lifecycle rules for an external bucket.

Check the five filer rules and the TTLs on volumes with these commands.

```bash
kubectl -n posthog exec sts/posthog-seaweedfs -- sh -c 'echo fs.configure | weed shell -master=127.0.0.1:9333'
kubectl -n posthog exec sts/posthog-seaweedfs -- sh -c 'echo volume.list | weed shell -master=127.0.0.1:9333'
```

The `6m` prefix uses `6M` (months). The chart records which TTLs it sets on the data volume.
Setting `replayExpiry: false` or switching buckets resets those TTLs to `0m` for future writes
in the old bucket. Existing blobs keep their TTL. Matching manual rules stay in place. If a
prefix already has a different TTL, startup stops. Resolve the conflicting rule or disable
chart-managed expiry. Before rolling back to a version without this feature, disable expiry
and wait for the SeaweedFS pod to become ready so it can reset its rules.

## Where to look

```bash
kubectl -n posthog get pods
kubectl -n posthog logs deploy/posthog-web -c web --tail=100
kubectl -n posthog logs $(kubectl -n posthog get jobs -l app.kubernetes.io/component=migrate --sort-by=.metadata.creationTimestamp -o name | tail -1) --tail=50
kubectl -n posthog exec posthog-clickhouse-0 -c clickhouse -- clickhouse-client -q "SELECT event, count() FROM posthog.events GROUP BY event"
```

`e2e/diagnose.sh <namespace>` prints container exit reasons, previous logs of crash-looping
containers and events in one go (it is what CI runs on failure).
