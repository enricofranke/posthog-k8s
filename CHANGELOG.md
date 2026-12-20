# Changelog

All notable changes to the chart. The format follows [Keep a Changelog](https://keepachangelog.com/);
versions follow [SemVer](https://semver.org/). `appVersion` is the upstream PostHog commit the
chart data was generated from.

## [0.5.0] - Unreleased

### Added
- `objectStorage.bundled.replayExpiry`: session replays in the bundled SeaweedFS are deleted when
  the project's recording retention says so. PostHog writes each recording under
  `session_recordings/<period>/` and leaves the deletion to S3 lifecycle rules, which SeaweedFS
  lacks, so replays were kept forever and filled the volume. The SeaweedFS pod now puts a filer TTL
  on each of PostHog's prefixes (30d, 90d, 6m, 1y, 5y) at start, and exits if one of them does not
  take. It applies to blobs written from then on; older ones stay until deleted by hand.
- `objectStorage.bundled.volumeSizeLimitMB` (`-master.volumeSizeLimitMB`), which `replayExpiry`
  requires: SeaweedFS frees a TTL volume only once its last write has expired, and at the default
  30000 MB a volume keeps taking replays for months.

### Changed
- Upstream PostHog `91bf421c` (2026-12-09), was `95129769` (2026-12-03). No service is added or
  removed; web, worker, temporal-django-worker and plugins get upstream's internal capture and
  feature-flags URLs (`CAPTURE_INTERNAL_URL`, `CAPTURE_AI_INTERNAL_URL`,
  `CAPTURE_REPLAY_INTERNAL_URL`, `FEATURE_FLAGS_SERVICE_URL`), pointing at the chart's Services.
- tools/sync_upstream.py reads upstream's Caddyfile with balanced braces: upstream's object storage
  routes now use placeholders (`/{$OBJECT_STORAGE_PUBLIC_BUCKET}/*`), CEL expressions and a
  `respond 403` handle, which the generator stopped on (`caddy handle @objectstorage without
  reverse_proxy`). A handle that answers with a fixed status needs an entry in the new
  `excluded_routes` rule, and a route the router renders may only match on paths: anything else
  is reported instead of being dropped silently. The object storage routes stay out of the router,
  as before.
- `SESSION_RECORDING_V2_S3_BUCKET` follows `sessionReplay.storage.bucket` (default
  `objectStorage.bucket`) on every service: upstream now sets it as a literal `posthog`.
- temporal-django-worker gets the session replay endpoint from upstream, and the chart adds the
  replay keys next to it (`SESSION_RECORDING_V2_S3_ACCESS_KEY_ID`/`_SECRET_ACCESS_KEY`): without
  them PostHog falls back to the AWS default credential chain, which is empty there.
- `kafka-init` no longer creates `events_plugin_ingestion_async`, which upstream dropped from its
  topic list.
- `authProxy.image` is empty until the overlay for this PostHog commit is published, then pinned.

### Fixed
- Bundled SeaweedFS: only the S3 gateway listens on the pod network. The master, volume server and
  filer (HTTP and gRPC, none authenticated) bind to loopback, as in upstream's compose, and the
  Iceberg and Lance catalogs are off. The image moves to 4.54: upstream pins 4.49 or later because
  earlier releases accept identity changes over the S3 gRPC port from any client. Existing data is
  read as is (checked 4.29 → 4.54 on the same volume).
- Upgrades from an install whose ClickHouse migration `0273` built the v3 query_log archive (seen
  on a chart 0.2.x install) stopped the migrate Job at `0378_hobby_query_log_archive_v3_one_layer`
  with `THERE_IS_NO_COLUMN` for `log_comment`, and web crash-looped on the pending ClickHouse
  migrations. 0378 keeps the existing `sharded_query_log_archive_v3` and
  `writable_query_log_archive_v3` and creates a view that writes `log_comment`, which migration
  `0391` only adds later. `migrations.queryLogArchiveLogComment` (default on) adds the column to
  those two tables before `bin/migrate`, as 0391 does (log line `query-log-archive log_comment:`).
  On 0.4.0, run the two `ALTER TABLE ... ADD COLUMN IF NOT EXISTS log_comment ...` statements of
  `charts/posthog/files/migrate/query_log_archive_log_comment.py` by hand, then delete the failed
  migrate Job so the next sync creates it again.

## [0.4.0] - 2026-12-03

### Changed
- Upstream PostHog `95129769` (2026-12-03), was `4ba4b09d` (2026-11-03).
- PersonHog takes over person writes (`PERSONHOG_WRITE_PATH=leader`): new services
  `personhog-leader`, `personhog-writer`, `personhog-router-leader`, `personhog-identity`,
  `personhog-publisher` and `personhog-changelog-relay`, coordinated through a new `etcd`
  StatefulSet (1 Gi volume).
- Ingestion is split upstream: `ingestion-general` is gone. Rust consumers
  (`ingestion-analytics-{main,historical,overflow}-consumer`, `ingestion-heatmaps-consumer`,
  `ingestion-clientwarnings-consumer`) read Kafka and stream batches to Node processors
  (`ingestion-analytics-processor`, `ingestion-heatmaps-processor`,
  `ingestion-clientwarnings-processor`, gRPC on 6739); AI events get `ingestion-ai`.
- Two new one-shot Jobs, rendered like `migrate` as plain Jobs named after a hash of their spec
  instead of hooks, because the pods that need them never become ready without them:
  `personhog-etcd-init` seeds the PersonHog changelog config in etcd, `cyclotron-node-migrate`
  creates and migrates the `cyclotron_node` database the CDP workers in `plugins` keep their jobs in.
  An init container holds each until its datastore (etcd, PostgreSQL) accepts connections, since a
  Job that starts before them uses up its retries within a minute. Upstream jobs without `hook` in
  tools/rules.yaml render this way.
- Upstream's `personhog-tables-ready` becomes an init container (psql in the bundled PostgreSQL
  image, connecting with `DATABASE_URL`) in every service that waits for the persons tables.
- Upstream dropped `asyncmigrationscheck`; its hook Job is gone.
- `ingestion-error-tracking` reaches cymbal by its fully qualified Service name
  (`<release>-cymbal.<namespace>.svc.<clusterDomain>`). It resolves that host itself to spread
  teams over the cymbal pods, and with upstream's move to Node 26 the lookup no longer applies the
  pod's DNS search domains: the short name failed with `ESERVFAIL` and the consumer exited.
- The recording rasterizer gets `TEMPORAL_SECRET_KEY` (the value of `SECRET_KEY`, which Django
  encrypts Temporal payloads with by default) instead of `SECRET_KEY` and `INTERNAL_API_SECRET`.
  Upstream's worker no longer reads those, refuses to start without the Temporal key, and fetches
  recordings with a token that arrives with each render.
- `web` follows upstream's start script: granian workers share one preloaded Django
  (`POSTHOG_GRANIAN_PRELOAD`), take connections from one listen socket and are replaced after six
  hours. `worker` freezes Django's heap before forking (`GC_FREEZE_BEFORE_POOL_FORK`).
- Settings the hobby `.env` may set render upstream's default instead of a copy kept in the rules,
  so they follow upstream: `OPENAI_MODEL` is now `gpt-6-luna` (was `gpt-4.1-mini`).
- The bundled Redpanda keeps a topic for at most 24 hours or 1 GiB per partition (set by
  `kafka-init` on every start, as upstream does).
- Startup probes get `timeoutSeconds: 5` like the readiness probes; with the default of 1 s an exec
  probe (zookeeper, etcd, redis) could time out on a busy node (from the ingresse fork).
- `authProxy.image` pins the overlay built on this PostHog commit (amd64 and arm64, signed by the
  overlay workflow from main). The overlay keeps upstream's new Slack tool callbacks (`/complete/slack-tool-connect/`,
  `/complete/slack-tool-connected/`) open with `passwordLogin: false`: they connect an integration
  for a logged-in user.

### Added
- `posthog.env`: env entries that replace upstream's entry of the same name in every service that
  has one, for PostHog's instance configuration (see Upgrade notes).
- `CDP_SEALED_STATE_KEYS` in the chart's Secret (`posthog.secrets.cdpSealedStateKeys`, generated
  when empty; optional in `posthog.existingSecret`): seals login codes and reset links on the CDP
  intake topic.
- `postgresql.cyclotronNodeDatabase` (default `cyclotron_node`). The URL is built from the chart's
  PostgreSQL settings with the password from `PGPASSWORD`, so CloudNativePG's Secret works as it is;
  `secrets.keys.CYCLOTRON_NODE_DATABASE_URL` takes a full URL instead.
- `router.service.annotations` (from the cxmlabs fork).
- `services.<name>.automountServiceAccountToken` for a service that needs the Kubernetes API,
  default `false` (from the cxmlabs fork).
- tools/sync_upstream.py: `default: true` variables, `waits` (compose one-shots that become init
  containers) and the node image on GHCR (`NODE_IMAGES_REGISTRY_URL`).

### Upgrade notes
- **Email:** PostHog now reads the SMTP settings (and the Slack, Teams and GitHub app credentials)
  from the environment only. Values saved on the instance settings page stop working; move them to
  `posthog.env` ([docs/production.md](docs/production.md#email-and-other-instance-configuration)).
- **External PostgreSQL:** `plugins` needs the `cyclotron_node` database. The
  `cyclotron-node-migrate` Job creates it when the user may `CREATE DATABASE`; otherwise create it
  first (CloudNativePG: a `Database` resource, see docs/production.md § 2). With
  `postgresql.external.urlKey` and no `passwordKey`, rendering fails until you set `passwordKey` or
  map `secrets.keys.CYCLOTRON_NODE_DATABASE_URL`.
- With `posthog.existingSecret`, add `CDP_SEALED_STATE_KEYS` (`openssl rand -base64 24`) to seal
  login codes on the CDP intake topic; without it they stay unsealed, as before.
- 15 more pods (51 with default values) and about 2.3 GiB more memory requests.
- Every pod restarts. `ingestion-general` is removed; the new consumers continue from its
  committed offsets, since they use the same consumer groups (`clickhouse-ingestion`,
  `-historical`, `-overflow`, `-ai`, `heatmaps_ingestion`). PersonHog, the processors and
  `plugins` may restart a few times until `migrate`, `personhog-etcd-init` and
  `cyclotron-node-migrate` have finished.

## [0.3.0] - 2026-11-29

### Added
- Trusted-header login ([docs/auth-proxy.md](docs/auth-proxy.md)): with `authProxy.enabled`, users
  an authenticating proxy asserts on the app listener are logged in, and their member and admin
  memberships follow the proxy's groups (`authProxy.groups`, organizations by slug or ID). Users
  without a mapped group get 403 and no account; owner is never granted or removed; a user left
  without an organization is deactivated and reactivated when access comes back.
- The login is a Django module (`overlay/`) delivered as an overlay image for `web`
  (`authProxy.image`, built on the pinned PostHog image), pinned in this release as
  `ghcr.io/enricofranke/posthog-k8s/posthog-web:4ba4b09d…-096f1d0749bb@sha256:e4871b21…`
  (linux/amd64, linux/arm64). The image tag names the PostHog commit and a hash of the module,
  the build refuses a base that is not pinned by digest, and the module is root-owned and
  read-only in the image. With `images.overrides.posthog`, build the overlay on your image.
- `.github/workflows/overlay.yml` builds the overlay on every pull request that touches it, for
  linux/amd64 and linux/arm64 on native runners, and publishes it from `main` as
  `ghcr.io/enricofranke/posthog-k8s/posthog-web:<make overlay-tag>`, signed with cosign
  (keyless); the job summary prints the `authProxy.image` pin.
- `authProxy.passwordLogin: false` turns off PostHog's own ways in (login, signup, invite
  acceptance, password reset, email verification, passkey, social, partner and Django admin login).
- docs/auth-proxy.md: how to check that the cluster enforces the NetworkPolicy (without it every
  pod that reaches the app listener can log in as anyone), what happens when the proxy stops
  sending groups and how to recover, MFA belongs in the identity provider.
- The router's app listener adds `X-Posthog-K8s-Auth-Proxy` with a shared secret to what it
  forwards to `web`, replacing any copy the client sent, so that `web` can tell proxy traffic from
  requests other pods send to it directly. `web` ignores the identity headers without it, answers
  400 when one of them or the secret header occurs more than once or under another spelling
  (`X_Forwarded_Groups`), and takes the secret off the request once it is checked.
- `AUTH_PROXY_SECRET`: `authProxy.sharedSecret`, generated when empty, read from
  `posthog.existingSecret` or mapped with `secrets.keys.AUTH_PROXY_SECRET`. Caddy reads it from its
  environment; neither the router nor `web` starts with one that is empty, shorter than 32
  characters, or not printable ASCII.
- `authProxy.emailHeader`: accounts are matched by email, so the proxy must only assert verified
  addresses.
- `values.schema.json` for `authProxy` and `networkPolicy`: unknown `authProxy` keys, header names
  with an underscore or set to null, an inline `sharedSecret` shorter than 32 characters, a `level`
  other than member/admin and peers that are not NetworkPolicy peers are rejected at render time.
- `serviceAccount.{create,name,annotations,labels}`: the ServiceAccount every pod runs as (the
  namespace's `default` until now, still the default). `services.<name>.serviceAccountName`
  overrides it per upstream service.
- `objectStorage.auth: serviceAccount`: object storage without an access key. The key variables
  render empty, so every S3 client uses its SDK's default credential chain, i.e. the identity of the
  pod's ServiceAccount; the chart Secret no longer carries object storage keys, and the
  "endpoint is set: provide accessKeyId" check is skipped. Needs an external endpoint.
  `sessionReplay.storage` keeps its own keys when it has them.
- `objectStorage.serviceAccount.*`: a separate ServiceAccount for only the services and jobs that
  read object storage credentials (decided from their env in upstream.yaml: web, worker, plugins,
  temporal-django-worker, feature-flags, hypercache-server, cymbal, cymbal-resolution,
  ingestion-general, ingestion-sessionreplay, recording-api, the rasterizer, migrate and the hooks),
  so the identity is not granted to ClickHouse, Kafka, Redis and the rest.
- `objectStorage.webIdentity.*`: mounts a projected ServiceAccount token into those services and
  sets `AWS_ROLE_ARN` / `AWS_WEB_IDENTITY_TOKEN_FILE` (and `AWS_ENDPOINT_URL_STS`), for any S3 store
  whose STS supports `AssumeRoleWithWebIdentity`, without a platform webhook.

### Changed
- The ingest listener always strips `authProxy.userHeader`, `emailHeader`, `groupsHeader` and the
  shared-secret header; `router.stripHeaders` lists additional headers.
- `networkPolicy.enabled`: the router is no longer covered by the policy that lets the release's
  pods reach each other. Its ingest port accepts the release's pods and `ingestIngressFrom`, its
  app port `appIngressFrom` only.
- `authProxy.enabled: true` fails to render without `networkPolicy.enabled: true` and a non-empty
  `networkPolicy.appIngressFrom`, or when two of its headers share a name.
- docs/production.md: the Teleport example sends `X-Forwarded-Email` from an email trait instead of
  `X-Forwarded-User` from `internal.logins`.

### Upgrade notes
- With `networkPolicy.enabled`, pods of the release can no longer open the router's app listener.
  If one of yours does (a `siteUrl` that points at the router Service, for example), name it in
  `networkPolicy.appIngressFrom`.
- With default values only the router changes: its ingest listener also strips
  `X-Posthog-K8s-Auth-Proxy`, and its pods restart once (new pod annotation). Everything else
  renders as in 0.2.1: no ServiceAccount is created, no pod sets `serviceAccountName`,
  `automountServiceAccountToken` stays `false` everywhere, and `web` keeps PostHog's image until
  `authProxy.enabled` is set.


## [0.2.1] - 2026-11-04

### Changed
- The chart's own images are pinned by digest like the upstream ones: Caddy for the router and the
  gemini-gateway (`caddy:2.10-alpine`), the bundled PostgreSQL (`postgres:15.12-alpine`) and the
  bundled SeaweedFS (`chrislusf/seaweedfs:4.29`). The digest (of the multi-arch index) is part of
  the value, `router.image` and `*.image.tag` read `tag@sha256:...`; override tag and digest
  together, a tag without a digest follows the tag. With `images.pinDigests: false` the digest is
  dropped, as for the upstream images.

### Upgrade notes
- No upstream change: the PostHog services, the migrate Job and the hooks render as in 0.2.0. The
  router, gemini-gateway and bundled PostgreSQL/SeaweedFS pods restart once, on the image the tag
  pointed to at release time.

## [0.2.0] - 2026-11-03

### Changed
- Upstream PostHog `4ba4b09d` (2026-11-03), was `18b824b7` (2026-09-11).
- ClickHouse runs PostHog's build, as upstream does: `ghcr.io/posthog/clickhouse-posthog:26.9.5.2-posthog-aca5bdabb92f`
  (was `clickhouse/clickhouse-server:26.6.2.158`). users.xml gains JSON-type settings in the default
  profile, user_defined_function.xml two UDFs (`JSONCleanPostHogEvent`, `JSONDropKeysPool`).
- capture, replay-capture: topics come from the `CAPTURE_OUTPUT_*` variables; the
  `CAPTURE_V1_SINK_*` variables are gone. capture no longer reads `CAPTURE_ANALYTICS_AI_EVENTS_TOPIC`;
  it sends `$ai_*` events to `CAPTURE_OUTPUT_AI_MAIN_TOPIC` (default `events_plugin_ingestion_ai`).
- feature-flags and hypercache-server read the HyperCache S3 tier from the configured object storage
  (credentials by reference).
- temporal-django-worker gets recording-api URL and credentials (recording deletion) and personhog.
- New Kafka topics `clickhouse_email_status` and `realtime_only_events_json`.
- The web start script mirrors upstream's optional `POSTHOG_GRANIAN_SHARED_SOCKET` mode.
- The wait-for-migrations init container of web and the workers gets a 2Gi memory limit (was 1Gi),
  configurable as `migrations.waitResources`: with upstream on Django 6.1, `manage.py migrate --check`
  was OOM-killed at 1Gi.
- The `asyncmigrationscheck` hook gets 2Gi (was 1Gi) for the same reason: `run_async_migrations
  --check` was OOM-killed, and the Argo CD sync waited on the hook.

### Added
- `capture-ai` (AI events on `/i/v0/ai` and `/i/v1/ai/events`, now routed on both listeners) and
  `property-defs-ai` services.
- `recording-rasterizer` (`rasterizer.*`): upstream's Node.js worker that renders recordings to
  video in chrome-headless-shell, for Replay Vision scans and replay video exports. They wait on
  `rasterization-task-queue`, which the single-queue setting does not collapse, and upstream's
  hobby compose has no such worker. Chromium's sandbox needs a Localhost seccomp profile
  (`docs/seccomp/chrome-sandbox.json`, `rasterizer.seccompProfile`); with `networkPolicy.enabled`
  an egress policy keeps the browser off private addresses. See docs/rasterizer.md.
- `gemini-gateway` (`geminiGateway.*`, off by default): a Gemini-only stand-in for PostHog's AI
  gateway. Upstream's Replay Vision builds its Gemini client only through that gateway
  (`AI_GATEWAY_URL`), which PostHog does not publish, so scans failed with `GatewayNotConfiguredError`.
  A Caddy proxy checks an internal token, swaps in the Gemini key, drops PostHog's label headers and
  keeps resumable uploads on itself; web, worker and temporal-django-worker get `AI_GATEWAY_URL` and
  `AI_GATEWAY_API_KEY`. Secrets `GEMINI_API_KEY` and `AI_GATEWAY_API_KEY`. See docs/gemini-gateway.md.
- Generator: `extra_images` in rules.yaml for images of chart-native services, pinned like the
  compose images.
- `temporal-schedules`: a post-install/post-upgrade hook Job that creates PostHog's Temporal
  schedules (see Fixed). `temporal.schedules.enabled`.
- `temporal-search-attributes`: a post-install/post-upgrade hook Job that registers PostHog's custom
  Temporal search attributes with upstream's `manage.py register_temporal_search_attributes`. It adds
  only missing attributes, so existing ones are left alone. `temporal.searchAttributes.{enabled,namespace}`.
- Secrets `INTERNAL_REQUEST_TOKEN` (Django -> feature-flags), `RECORDING_API_JWT_SECRET`
  (Django -> recording-api) and `CLICKHOUSE_SIGNALS_PASSWORD` (new read-only ClickHouse user
  `signals`). Values: `posthog.secrets.internalRequestToken`, `posthog.secrets.recordingApiJwtSecret`,
  `clickhouse.users.signals`.
- `migrations.sessionsV3Reset` (default on): before `bin/migrate`, the migrate Job rebuilds an empty
  `raw_sessions_v3` that still has the old shape. It drops the empty v3 tables and views and forgets
  the v3 migration records, so the migrations recreate them with today's definitions. Forgetting the
  records alone is not enough, because the replayed 0149 keeps the old tables and fails on its
  `uniqMerge` view. A v3 table that holds rows stops the Job with the manual steps. Dry run:
  `SESSIONS_V3_RESET_DRY_RUN=1`.

### Fixed
- Temporal workflows on any task queue other than the default never ran (Replay Vision, session
  replay and video exports, PostHog AI, batch exports): web, worker and temporal-django-worker now
  set `TEMPORAL_USE_SINGLE_TASK_QUEUE=true` (upstream PostHog/posthog#123069), so the one
  temporal-django-worker polls every workflow.
- Starting a workflow failed with `Namespace default has no mapping defined for search attribute
  PostHogTeamId`: Temporal with SQL visibility had none of PostHog's custom search attributes.
- None of PostHog's Temporal schedules existed, so the periodic work never ran: the Replay Vision
  reconciler (enabled scanners got no sweep schedule and never scanned), insight alerts,
  subscriptions, error tracking digests. Upstream's `bin/migrate` skips `schedule_temporal_workflows`
  when `DEPLOYMENT=hobby`, which the hobby env sets. A new `temporal-schedules` hook Job
  (post-install/post-upgrade, after the search attributes) runs it; `temporal.schedules.enabled`.
  Cloud-only schedules (usage reports, CRM sync) stay off because `CLOUD_DEPLOYMENT` is unset.
- Replay Vision failed every scan with `ExportedAsset ... produced empty video bytes`:
  temporal-django-worker had no `OBJECT_STORAGE_ENABLED` (hobby sets it on web and worker only,
  PostHog defaults to false), so it read the rendered videos through the disabled-storage stub.
- The recording rasterizer stayed up without polling after a Temporal restart (worker state
  `FAILED`, `/_health` still 200), so scans waited until they timed out. The chart runs it behind a
  watcher that exits on that state (`rasterizer.exitOnWorkerFailure`, `rasterizer.command`).
- temporal-django-worker ran out of memory on the first Replay Vision sweep (the SDK default allows
  100 parallel activities). It now sets `MAX_CONCURRENT_ACTIVITIES=10`, overridable by name.

- Argo CD: every sync after the first failed on the migrate Job (`Job.batch ... is invalid:
  spec.selector: Required value`): `Replace=true` cannot replace an existing Job, because the API
  server defaults the selector only on create. The Job name now carries a hash of its rendered spec
  and the annotation is gone, so a sync re-applies the finished Job unchanged.
- Argo CD ran the migrations again every day: the TTL controller deleted the finished migrate Job
  after 24 hours and self-heal recreated it. The migrate Job has no `ttlSecondsAfterFinished` any
  more; superseded ones carry `argocd.argoproj.io/compare-options: IgnoreExtraneous`.

### Upgrade notes
- Replay Vision no longer reads `REPLAY_VISION_GEMINI_API_KEY` or `GEMINI_API_KEY`: enable
  `geminiGateway` and map your Gemini key with `secrets.keys.GEMINI_API_KEY` (docs/gemini-gateway.md).
  Setting `AI_GATEWAY_URL` also points PostHog's other gateway features at it; they get 501 for
  OpenAI/Anthropic models, as they failed without a gateway before.
- Replay Vision and replay video exports need the new `recording-rasterizer`, and it needs a
  seccomp profile on the nodes: install `docs/seccomp/chrome-sandbox.json` and set
  `rasterizer.seccompProfile` (docs/rasterizer.md). Until then the pod logs
  `No usable sandbox!` and restarts; `rasterizer.enabled: false` turns it off.
- Argo CD: after the upgrade, delete the old `posthog-migrate-*` Job (it predates
  `IgnoreExtraneous` and shows as requiring pruning). If a sync is stuck retrying the old Job's
  `Replace`, terminate the operation first.
- PostgreSQL 15 or newer is required: upstream moved to Django 6.1, and `posthog/settings/service_requirements.py`
  now asks for `>=15.0.0`. The bundled image is 15.12; check `SELECT version()` on an external server
  before upgrading.
- ClickHouse migration `0364_sessions_v3_more_ad_ids` creates the `raw_sessions_v3` materialized views
  again with the new table shape (`uniq` states instead of `uniqExact`), and its `IF NOT EXISTS` keeps an
  existing table. Every install from before 2026-10-28 has that table in the old shape (empty, because
  migration 0178 had dropped its views), and views that cannot write to it would make every insert into
  `sharded_events` fail. The migrate Job handles this on its own (`migrations.sessionsV3Reset`, see
  Added). Its log line starting `sessions-v3 reset:` says what it did. If your v3 table holds rows,
  the Job stops and prints the manual steps instead. Check beforehand with
  `SELECT count() FROM sharded_raw_sessions_v3` and `SHOW CREATE TABLE sharded_raw_sessions_v3`.
- `posthog.existingSecret` / `secrets.keys` (Argo CD): add `INTERNAL_REQUEST_TOKEN` and
  `RECORDING_API_JWT_SECRET` to the app Secret. Both references are optional, so pods start without
  them, but flag test evaluation in the UI fails and recording-api keeps accepting the shared
  `INTERNAL_API_SECRET`. Add `CLICKHOUSE_SIGNALS_PASSWORD` to your ClickHouse Secret and map it in
  `secrets.keys`; unmapped, it lands in the chart's own Secret, which Argo CD regenerates on every render.
- ClickHouse restarts on a newer release (26.6 -> 26.9, PostHog's build). Back it up first; going
  back to 26.6 after 26.9 has written data is not supported.
- Workflows that were already started on the per-product queues stay there and never run; terminate
  them. Per-object Temporal schedules (batch exports, warehouse syncs) created before this version
  keep their old queue until they are saved again.
- If you overrode `CAPTURE_ANALYTICS_AI_EVENTS_TOPIC` on capture, move the override to
  `CAPTURE_OUTPUT_AI_MAIN_TOPIC`, and make sure a consumer reads that topic (ingestion-general in
  combined mode reads `events_plugin_ingestion_ai` only in current posthog-node images).
- The node services use `posthog/posthog-node:latest`, as upstream's compose does. On Docker Hub that
  tag was last published on 2026-03-31; current builds are on `ghcr.io/posthog/posthog-node`. To run
  them at the same code level as Django, override the image, e.g.
  `images.overrides.posthog-node: {repository: ghcr.io/posthog/posthog-node, digest: <digest of :latest>}`.

## [0.1.1] - 2026-09-12

### Added
- `services.<name>.persistence.selector` and `extraOverrides` to bind StatefulSet claims to
  pre-provisioned PersistentVolumes (local volumes by label).
- `services.<name>.env` overrides upstream variables by name instead of duplicating them.
- Schema seed attached to releases; docs: production walkthrough, Argo CD, troubleshooting.

### Fixed
- Release workflow: cosign signature push (docker login).

## [0.1.0] - 2026-09-12

First alpha release.

### Added
- First public version of the chart, generated from PostHog `18b824b7` (2026-09-11).
- All hobby services rendered as Deployments/StatefulSets: web, worker, temporal-django-worker,
  plugins, ingestion-{general,sessionreplay,error-tracking,logs,traces}, recording-api, capture,
  replay-capture, capture-logs, feature-flags, property-defs, hypercache, livestream, personhog,
  cymbal, browserless, ClickHouse, Zookeeper, Redpanda, Redis, Valkey, Temporal.
- Router (Caddy) with separate `app` and `ingest` listeners; the ingest listener only forwards SDK
  paths and strips identity headers.
- Bundled PostgreSQL and SeaweedFS for evaluation; external PostgreSQL and S3 for production.
- Secrets by reference (`existingSecret`, `secrets.keys`), generated once when absent.
- Images pinned by digest at sync time.
- `migrate`, `kafka-init` and `asyncmigrationscheck` as Helm/Argo hooks.
- CI: generator tests, helm lint/unittest, kubeconform, Caddyfile validation, end-to-end install
  and smoke test on kind.
- Schema seed (`seed.hostPath` / `seed.existingClaim`): restore a pre-migrated PostgreSQL dump and
  ClickHouse backup on first start instead of running every migration; CI caches one per upstream
  commit.
- Compose-name aliases (`compatAliases.enabled`): ExternalName Services for `db`, `kafka`,
  `clickhouse`, `temporal`, ... because PostHog's code uses those names as defaults.
