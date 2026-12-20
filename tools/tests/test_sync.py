"""Unit tests for the generator: compose merging, env rewriting, Caddy route extraction and the
guard rails that turn an unknown upstream change into a hard error."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sync_upstream as su  # noqa: E402

RULES = yaml.safe_load((Path(__file__).resolve().parents[1] / "rules.yaml").read_text())


class FakeSource:
    def __init__(self, files: dict[str, str], dirs: dict[str, list[str]] | None = None):
        self.files, self.dirs, self.ref, self.repo, self.hashes = files, dirs or {}, "a" * 40, "x/y", {}

    def file(self, path: str) -> bytes:
        if path not in self.files:
            raise su.SyncError(f"missing {path}")
        return self.files[path].encode()

    def listdir(self, path: str) -> list[str]:
        return self.dirs.get(path, [])


def test_merge_service_overrides_env_and_extends_lists():
    base = {"image": "a", "environment": {"A": "1", "B": "2"}, "volumes": ["x:/x"], "depends_on": ["db"]}
    over = {"environment": ["B=3", "C=4"], "volumes": ["y:/y"], "depends_on": ["kafka"]}
    out = su.merge_service(base, over)
    assert out["environment"] == {"A": "1", "B": "3", "C": "4"}
    assert out["volumes"] == ["x:/x", "y:/y"]
    assert out["depends_on"] == ["db", "kafka"]


def test_bool_env_values_become_lowercase_strings():
    assert su.env_to_dict({"X": True, "Y": False, "Z": 3}) == {"X": "true", "Y": "false", "Z": "3"}


def test_env_rewrites_hosts_secrets_and_variables():
    rw = su.Rewriter(RULES)
    env = rw.env(
        "web",
        {
            "REDIS_URL": "redis://redis7:6379/",
            "KAFKA_HOSTS": "kafka:9092",
            "SECRET_KEY": "$POSTHOG_SECRET",
            "SITE_URL": "https://$DOMAIN",
            "DATABASE_URL": "postgres://posthog:posthog@db:5432/posthog",
            "ENCRYPTION_SALT_KEYS": "00beef0000beef0000beef0000beef00",
            "PLAIN": "value",
            "OPT_OUT_CAPTURE": "${OPT_OUT_CAPTURE:-false}",
        },
    )
    by = {e.name: e for e in env}
    assert by["REDIS_URL"].tpl and 'include "posthog.host" (list $ "redis")' in by["REDIS_URL"].value
    assert by["KAFKA_HOSTS"].value == '{{ include "posthog.host" (list $ "kafka") }}:9092'
    assert by["SECRET_KEY"].secret == "SECRET_KEY"
    assert by["SITE_URL"].secret is None and by["SITE_URL"].tpl
    assert by["DATABASE_URL"].secret == "DATABASE_URL"
    assert by["ENCRYPTION_SALT_KEYS"].secret == "ENCRYPTION_SALT_KEYS"
    assert by["PLAIN"].value == "value" and not by["PLAIN"].tpl
    assert "optOutCapture" in by["OPT_OUT_CAPTURE"].value
    assert rw.problems == []


def test_unknown_variable_and_storage_host_are_problems():
    rw = su.Rewriter(RULES)
    rw.env("svc", {"A": "$NEW_THING", "B": "http://seaweedfs:8333"})
    assert any("unknown compose variable $NEW_THING" in p for p in rw.problems)
    assert any("storage/dropped host 'seaweedfs'" in p for p in rw.problems)


def test_double_dollar_is_a_literal_dollar_not_a_variable():
    rw = su.Rewriter(RULES)
    out, tpl = rw.command("kafka-init", ["-c", "X=$$((ELAPSED + 2)); rpk --brokers kafka:9092"])
    assert out[1].startswith("X=$((ELAPSED + 2))")
    assert 'include "posthog.host" (list $ "kafka")' in out[1]
    assert tpl and rw.problems == []


def test_host_rewrite_does_not_touch_substrings():
    rw = su.Rewriter(RULES)
    text, changed = rw.rewrite_hosts("postgres://x@mydb:5432/webdb kafkaesque", "s", "n")
    assert not changed and text == "postgres://x@mydb:5432/webdb kafkaesque"


def test_parse_caddy_routes_extracts_matchers_targets_and_fallback():
    caddy = """
    @capture {
        path /e
        path /e/*
    }
    @livestream {
        path /livestream/*
    }
    handle @livestream {
        uri strip_prefix /livestream
        reverse_proxy livestream:8080 {
            flush_interval -1
        }
    }
    handle @capture {
        reverse_proxy capture:3000
    }
    handle {
        reverse_proxy web:8000
    }
    """
    routes = su.parse_caddy_routes(caddy)
    names = {r["name"]: r for r in routes}
    assert names["capture"]["paths"] == ["/e", "/e/*"] and names["capture"]["port"] == 3000
    assert names["livestream"]["stripPrefix"] == "/livestream" and names["livestream"]["streaming"]
    assert names["app"]["fallback"] and names["app"]["service"] == "web"


# Shape of upstream's object storage routes since 2026-12: placeholders, several paths on one line,
# conditions besides path (a CEL heredoc and a backquoted expression, both with braces) and a
# handle that only answers 403.
CADDY_OBJECT_STORAGE = """
    @objectstorage-object {
        method GET HEAD PUT
        path /{$$OBJECT_STORAGE_PUBLIC_BUCKET}/*
        not path /{$$OBJECT_STORAGE_PUBLIC_BUCKET}/ /{$$OBJECT_STORAGE_PUBLIC_BUCKET}/session_recordings*
        expression <<CEL
            {query}.matches('(^|&)X-Amz-Signature=[0-9a-f]{64}(&|$$)')
            && !{http.request.uri.path}.contains('}')
            CEL
    }
    @objectstorage-post-policy {
        method POST
        path /{$$OBJECT_STORAGE_PUBLIC_BUCKET} /{$$OBJECT_STORAGE_PUBLIC_BUCKET}/
        expression `{query} == ''`
    }
    @objectstorage {
        path /posthog
        path /posthog/*
    }
    handle @objectstorage-object {
        reverse_proxy objectstorage:19000
    }
    handle @objectstorage-post-policy {
        reverse_proxy objectstorage:19000
    }
    handle @objectstorage {
        respond 403
    }
    handle {
        reverse_proxy web:8000
    }
"""


def test_parse_caddy_routes_reads_conditions_placeholders_and_fixed_responses():
    names = {r["name"]: r for r in su.parse_caddy_routes(CADDY_OBJECT_STORAGE)}
    obj = names["objectstorage-object"]
    assert obj["paths"] == ["/{$$OBJECT_STORAGE_PUBLIC_BUCKET}/*"]
    assert obj["conditions"] == ["method", "not", "expression"]
    assert obj["service"] == "objectstorage" and obj["port"] == 19000
    post = names["objectstorage-post-policy"]
    assert post["paths"] == ["/{$$OBJECT_STORAGE_PUBLIC_BUCKET}", "/{$$OBJECT_STORAGE_PUBLIC_BUCKET}/"]
    assert post["conditions"] == ["method", "expression"]
    assert names["objectstorage"] == {"name": "objectstorage", "paths": ["/posthog", "/posthog/*"], "respond": 403}
    assert names["app"]["fallback"]


def test_parse_caddy_routes_fails_on_a_handle_that_neither_proxies_nor_responds():
    with pytest.raises(su.SyncError, match="@x neither proxies nor responds"):
        su.parse_caddy_routes("@x {\n path /x\n}\nhandle @x {\n redir /y\n}\nhandle {\n reverse_proxy web:8000\n}\n")


MINI_BASE = """
services:
  worker: &worker
    command: ./bin/docker-worker-celery
    environment: &worker_env
      KAFKA_HOSTS: 'kafka'
  web:
    <<: *worker
    command: ./bin/start-backend
  proxy:
    image: caddy
    environment:
      CADDYFILE: |
        @capture {
            path /e/*
        }
        handle @capture {
            reverse_proxy capture:3000
        }
        handle {
            reverse_proxy web:8000
        }
  capture:
    image: ghcr.io/posthog/posthog/capture:master
    environment:
      ADDRESS: '0.0.0.0:3000'
      KAFKA_HOSTS: 'kafka:9092'
"""
MINI_HOBBY = """
services:
  web:
    extends: {file: docker-compose.base.yml, service: web}
    image: $REGISTRY_URL:$POSTHOG_APP_TAG
    environment:
      SITE_URL: https://$DOMAIN
      SECRET_KEY: $POSTHOG_SECRET
  worker:
    extends: {file: docker-compose.base.yml, service: worker}
    image: $REGISTRY_URL:$POSTHOG_APP_TAG
  proxy:
    extends: {file: docker-compose.base.yml, service: proxy}
  capture:
    extends: {file: docker-compose.base.yml, service: capture}
"""


def mini_rules() -> dict:
    rules = yaml.safe_load(yaml.safe_dump(RULES))
    rules["upstream"]["files"] = []
    rules["upstream"]["dirs"] = []
    rules["mounts"] = {}
    return rules


def test_build_end_to_end_on_a_miniature_compose():
    src = FakeSource({"docker-compose.base.yml": MINI_BASE, "docker-compose.hobby.yml": MINI_HOBBY, ".env.services": "REDIS_URL=redis://redis7:6379/\n"})
    data, files = su.build(mini_rules(), src, want_digests=False)
    assert set(data["services"]) == {"web", "worker", "capture"}
    web = data["services"]["web"]
    assert web["command"] == ["/bin/bash", "/chart/start.sh"], "hobby wrapper script replaced by the chart's start script"
    env = {e["name"]: e for e in web["env"]}
    assert env["SECRET_KEY"] == {"name": "SECRET_KEY", "secret": "SECRET_KEY"}
    assert env["IS_BEHIND_PROXY"]["value"] == "true", "env_extra applied"
    assert data["images"]["posthog"]["tag"] == "a" * 40
    assert data["images"]["capture"]["tag"] == "master"
    assert [r["name"] for r in data["routes"]] == ["capture", "app"]
    assert files == {}


def test_extra_images_are_added_for_chart_native_services():
    """templates/rasterizer.yaml uses an image the compose files do not define; it is pinned
    like the compose images, and a clash with a compose image is a problem, not an override."""
    src = FakeSource({"docker-compose.base.yml": MINI_BASE, "docker-compose.hobby.yml": MINI_HOBBY, ".env.services": "REDIS_URL=redis://redis7:6379/\n"})
    rules = mini_rules()
    rules["extra_images"] = {"recording-rasterizer": {"repository": "ghcr.io/posthog/posthog-recording-rasterizer", "tag": "master"}}
    data, _ = su.build(rules, src, want_digests=False)
    assert data["images"]["recording-rasterizer"] == {"repository": "ghcr.io/posthog/posthog-recording-rasterizer", "tag": "master"}
    rules["extra_images"] = {"capture": {"repository": "example/capture", "tag": "1"}}
    with pytest.raises(su.SyncError, match="extra_images: capture"):
        su.build(rules, src, want_digests=False)


def test_build_fails_loudly_on_a_new_upstream_service():
    hobby = MINI_HOBBY + "  brand-new-thing:\n    image: example/new:1\n"
    src = FakeSource({"docker-compose.base.yml": MINI_BASE, "docker-compose.hobby.yml": hobby, ".env.services": ""})
    with pytest.raises(su.SyncError, match="brand-new-thing.*new upstream"):
        su.build(mini_rules(), src, want_digests=False)


def with_caddy(extra: str) -> str:
    """MINI_BASE with extra matchers and handles before the fallback handle."""
    lines = "".join(f"        {line}\n" for line in extra.strip().splitlines())
    return MINI_BASE.replace("        handle {\n", lines + "        handle {\n", 1)


def build_with_caddy(extra: str) -> dict:
    src = FakeSource({"docker-compose.base.yml": with_caddy(extra), "docker-compose.hobby.yml": MINI_HOBBY, ".env.services": ""})
    data, _ = su.build(mini_rules(), src, want_digests=False)
    return {r["name"]: r for r in data["routes"]}


def test_fixed_responses_need_an_excluded_routes_rule():
    routes = build_with_caddy("@objectstorage {\n    path /posthog/*\n}\nhandle @objectstorage {\n    respond 403\n}")
    assert routes["objectstorage"]["excluded"]
    with pytest.raises(su.SyncError, match="@teapot answers 418 without a service.*excluded_routes"):
        build_with_caddy("@teapot {\n    path /tea\n}\nhandle @teapot {\n    respond 418\n}")


def test_conditions_are_fine_on_excluded_routes_and_refused_on_rendered_ones():
    routes = build_with_caddy("@os {\n    method GET\n    path /{$$BUCKET}/*\n}\nhandle @os {\n    reverse_proxy objectstorage:19000\n}")
    assert routes["os"]["excluded"]
    with pytest.raises(su.SyncError, match=r"@capture-post needs more than plain paths \(method\)"):
        build_with_caddy("@capture-post {\n    method POST\n    path /i/*\n}\nhandle @capture-post {\n    reverse_proxy capture:3000\n}")
    with pytest.raises(su.SyncError, match=r"@capture-bucket needs more than plain paths \(a placeholder in a path\)"):
        build_with_caddy("@capture-bucket {\n    path /{$$BUCKET}/*\n}\nhandle @capture-bucket {\n    reverse_proxy capture:3000\n}")


def test_rules_cover_every_hobby_service_kind_exactly_once():
    """A service must be either excluded, stateful, a job, or a plain workload with a ports entry."""
    for name in RULES["stateful"]:
        assert name in RULES["ports"], f"stateful {name} needs a ports entry"
    for name in RULES["jobs"]:
        assert name not in RULES["stateful"] and name not in RULES["excluded"]
    for name in RULES["excluded"]:
        assert name not in RULES["ports"], f"excluded {name} must not have ports"


def test_host_rewrite_needs_a_host_context():
    """A compose service name used as a plain value (PLUGIN_SERVER_MODE=recording-api) stays as is;
    the same word is rewritten in URLs, before a port, or as the whole value of a *_HOST variable."""
    rw = su.Rewriter(RULES)
    env = {e.name: e for e in rw.env("recording-api", {
        "PLUGIN_SERVER_MODE": "recording-api",
        "RECORDING_API_URL": "http://recording-api:6738",
        "CYMBAL_REMOTE_RESOLUTION_HOST": "cymbal-resolution",
        "TEMPORAL_HOST": "temporal",
        "KAFKA_HOSTS": "kafka",
        "SOME_LABEL": "kafka",
    })}
    assert env["PLUGIN_SERVER_MODE"].value == "recording-api" and not env["PLUGIN_SERVER_MODE"].tpl
    assert "posthog.serviceName" in env["RECORDING_API_URL"].value
    assert "cymbal-resolution" in env["CYMBAL_REMOTE_RESOLUTION_HOST"].value and env["CYMBAL_REMOTE_RESOLUTION_HOST"].tpl
    assert env["TEMPORAL_HOST"].tpl and env["KAFKA_HOSTS"].tpl
    assert env["SOME_LABEL"].value == "kafka" and not env["SOME_LABEL"].tpl
    assert rw.problems == []


def test_aliases_cover_every_helper_and_service_host():
    src = FakeSource({"docker-compose.base.yml": MINI_BASE, "docker-compose.hobby.yml": MINI_HOBBY, ".env.services": ""})
    data, _ = su.build(mini_rules(), src, want_digests=False)
    assert data["aliases"]["db"] == {"helper": "postgresql"}
    assert data["aliases"]["kafka"] == {"helper": "kafka"}
    assert data["aliases"]["capture"] == {"service": "capture"}
    assert "plugins" not in data["aliases"], "only services that are rendered get an alias"


def test_web_start_script_matches_upstream_docker_server_defaults():
    """files/chart/web/start.sh is upstream's bin/docker-server minus setpriv. Apart from comments,
    quoting and the privilege drop the two scripts must be the same, so any upstream change (a new
    default, a new launcher) fails here."""
    root = Path(__file__).resolve().parents[2] / "charts" / "posthog" / "files"
    upstream = (root / "upstream" / "bin" / "docker-server").read_text()
    ours = (root / "chart" / "web" / "start.sh").read_text()

    def code(text: str) -> list[str]:
        lines = []
        for line in text.splitlines():
            line = line.strip().replace("$DROP_PRIVILEGES ", "").replace('"', "")
            if line and not line.startswith("#") and not line.startswith("DROP_PRIVILEGES="):
                lines.append(line)
        return lines

    assert code(upstream) == code(ours), "start.sh is out of sync with bin/docker-server"
    assert "setpriv" not in ours.replace("does not call\n# setpriv", "").split("set -e", 1)[1]
    assert 'exec granian "$APP_TARGET"' in ours


def test_compose_merge_keys_in_environment_are_resolved():
    """Hobby shares env through YAML anchors merged into `environment` (`<<: *single-temporal-queue`);
    the merged variables must reach every service that merges them."""
    base = "services:\n  worker:\n    command: ./bin/docker-worker-celery\n"
    hobby = """
x-single-temporal-queue: &single-temporal-queue
    TEMPORAL_USE_SINGLE_TASK_QUEUE: 'true'
services:
  worker:
    extends: {file: docker-compose.base.yml, service: worker}
    environment:
      SITE_URL: https://$DOMAIN
      <<: *single-temporal-queue
"""
    src = FakeSource({"docker-compose.base.yml": base, "docker-compose.hobby.yml": hobby})
    services = su.load_compose(src, ["docker-compose.base.yml", "docker-compose.hobby.yml"])
    assert services["worker"]["environment"]["TEMPORAL_USE_SINGLE_TASK_QUEUE"] == "true"


def test_service_to_service_secrets_are_optional_references():
    """INTERNAL_REQUEST_TOKEN and RECORDING_API_JWT_SECRET come from the chart's secret (or
    posthog.existingSecret) as optional references; the HyperCache S3 credentials reuse the
    object-storage secret; LLM endpoint defaults stay literal."""
    rw = su.Rewriter(RULES)
    env = {e.name: e for e in rw.env("web", {
        "INTERNAL_REQUEST_TOKEN": "${INTERNAL_REQUEST_TOKEN:-}",
        "RECORDING_API_JWT_SECRET": "${RECORDING_API_JWT_SECRET:-}",
        "AWS_ACCESS_KEY_ID": "object_storage_root_user",
        "AWS_SECRET_ACCESS_KEY": "object_storage_root_password",
        "CLICKHOUSE_SIGNALS_PASSWORD": "signalspass",
        "OPENAI_BASE_URL": "${OPENAI_BASE_URL:-https://api.openai.com/v1}",
        "HEATMAP_BROWSERLESS_SCREENSHOT_COOKIES_ENABLED": "${HEATMAP_BROWSERLESS_SCREENSHOT_COOKIES_ENABLED:-false}",
    })}
    assert env["INTERNAL_REQUEST_TOKEN"].out() == {"name": "INTERNAL_REQUEST_TOKEN", "secret": "INTERNAL_REQUEST_TOKEN", "optional": True}
    assert env["RECORDING_API_JWT_SECRET"].out() == {"name": "RECORDING_API_JWT_SECRET", "secret": "RECORDING_API_JWT_SECRET", "optional": True}
    assert env["AWS_ACCESS_KEY_ID"].secret == "OBJECT_STORAGE_ACCESS_KEY_ID"
    assert env["AWS_SECRET_ACCESS_KEY"].secret == "OBJECT_STORAGE_SECRET_ACCESS_KEY"
    assert env["CLICKHOUSE_SIGNALS_PASSWORD"].secret == "CLICKHOUSE_SIGNALS_PASSWORD"
    assert env["OPENAI_BASE_URL"].value == "https://api.openai.com/v1"
    assert env["HEATMAP_BROWSERLESS_SCREENSHOT_COOKIES_ENABLED"].value == "false"
    assert rw.problems == []


def test_every_clickhouse_dev_password_is_replaced_by_the_chart():
    """Upstream's users.xml ships plaintext dev passwords (apipass, signalspass, ...). The ConfigMap
    template must swap each one for a from_env reference, otherwise a new upstream user would be
    reachable with a password that is public on GitHub."""
    import xml.etree.ElementTree as ET

    chart = Path(__file__).resolve().parents[2] / "charts" / "posthog"
    users = ET.parse(chart / "files" / "upstream" / "docker" / "clickhouse" / "users.xml").getroot().find("users")
    plaintext = {u.tag: u.findtext("password") for u in users if u.findtext("password")}
    template = (chart / "templates" / "configmaps.yaml").read_text()
    missing = {user: pw for user, pw in plaintext.items() if f'replace "<password>{pw}</password>"' not in template}
    assert plaintext and not missing, f"templates/configmaps.yaml does not replace these ClickHouse passwords: {missing}"


def test_github_token_is_sent_to_the_api_and_nowhere_else():
    api = su.API.format(repo="PostHog/posthog", ref="a" * 40, path="docker")
    raw = su.RAW.format(repo="PostHog/posthog", ref="a" * 40, path="docker-compose.base.yml")
    assert su.request_headers(api, "t0ken")["Authorization"] == "Bearer t0ken"
    assert "Authorization" not in su.request_headers(raw, "t0ken")
    assert "Authorization" not in su.request_headers("https://api.github.com.example.org/x", "t0ken")
    assert "Authorization" not in su.request_headers(api, "")



def test_default_rule_renders_the_compose_default_and_needs_one():
    """Settings the hobby .env may set render compose's default; a variable with that rule but no
    literal default is a problem, not an empty value."""
    rw = su.Rewriter(RULES)
    env = {e.name: e for e in rw.env("web", {"EMAIL_HOST": "${EMAIL_HOST:-}", "GRANIAN_WORKERS": "${GRANIAN_WORKERS:-2}"})}
    assert env["EMAIL_HOST"].value == "" and env["GRANIAN_WORKERS"].value == "2"
    assert rw.problems == []
    rw = su.Rewriter(RULES)
    rw.env("web", {"EMAIL_HOST": "$EMAIL_HOST", "OPENAI_MODEL": "${OPENAI_MODEL:-$OTHER}"})
    assert any("$EMAIL_HOST has no literal compose default" in p for p in rw.problems)
    assert any("$OPENAI_MODEL has no literal compose default" in p for p in rw.problems)


def test_node_image_from_the_ghcr_registry_variable():
    key, repo, tag = su.image_key(RULES, "plugins", "${NODE_IMAGES_REGISTRY_URL:-ghcr.io/posthog/posthog-node}:${POSTHOG_NODE_TAG:-latest}")
    assert (key, repo, tag) == ("posthog-node", "ghcr.io/posthog/posthog-node", None)
    with pytest.raises(su.SyncError):
        su.image_key(RULES, "plugins", "${NODE_IMAGES_REGISTRY_URL:-ghcr.io/posthog/posthog-node}:pinned")


WAIT_HOBBY = MINI_HOBBY + """
  personhog-tables-ready:
    image: postgres:15.12-alpine
    environment:
      PGPASSWORD: posthog
    entrypoint:
      - sh
      - -c
      - |
        until psql -h db -U posthog -d posthog -tAc "SELECT 1" | grep -q t; do sleep 5; done
    depends_on: [db]
"""


def test_wait_service_becomes_an_init_container_entry():
    """A compose one-shot that only waits is rendered as kind `wait` in a chart image, with the
    compose-only connection replaced; it registers no upstream image."""
    src = FakeSource({"docker-compose.base.yml": MINI_BASE, "docker-compose.hobby.yml": WAIT_HOBBY, ".env.services": ""})
    data, _ = su.build(mini_rules(), src, want_digests=False)
    wait = data["services"]["personhog-tables-ready"]
    assert wait["kind"] == "wait" and wait["image"] == "postgresql"
    assert wait["command"][:2] == ["sh", "-c"]
    assert wait["command"][2].startswith('until psql "$DATABASE_URL" -tAc')
    env = {e["name"]: e for e in wait["env"]}
    assert env["DATABASE_URL"] == {"name": "DATABASE_URL", "secret": "DATABASE_URL"}
    assert "postgresql" not in data["images"] and "personhog-tables-ready" not in data["images"]


def test_wait_replacement_that_no_longer_matches_fails_the_sync():
    src = FakeSource({"docker-compose.base.yml": MINI_BASE, "docker-compose.hobby.yml": WAIT_HOBBY.replace("-U posthog", "-U app"), ".env.services": ""})
    with pytest.raises(su.SyncError, match="wait replacement"):
        su.build(mini_rules(), src, want_digests=False)


def test_jobs_without_hook_stay_plain_jobs():
    """personhog-etcd-init and cyclotron-node-migrate gate pods that never become ready without
    them, so they must not be hooks (a hook waits for every pod under helm --wait)."""
    for name in ("personhog-etcd-init", "cyclotron-node-migrate"):
        assert "hook" not in RULES["jobs"][name]
