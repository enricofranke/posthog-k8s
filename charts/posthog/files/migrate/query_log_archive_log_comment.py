# Runs in the migrate Job right before bin/migrate (migrations.queryLogArchiveLogComment).
#
# ClickHouse migration 0378_hobby_query_log_archive_v3_one_layer moves hobby installs onto the v3
# query_log archive. It creates sharded_query_log_archive_v3 and writable_query_log_archive_v3 IF NOT
# EXISTS, then the materialized view from today's QUERY_LOG_ARCHIVE_V3_MV_SQL. Since PostHog 2026-11-20
# that view writes log_comment, a column that migration 0391 only adds later. An install whose 0273
# already built the v3 tables (seen on a chart 0.2.x install) keeps them without the column, so 0378
# fails with THERE_IS_NO_COLUMN and bin/migrate stops there.
#
# This adds the column to those two tables the way 0391 does, ahead of 0378. 0378 drops and recreates
# the other objects of the write path from today's definitions, and 0391's ADD COLUMN IF NOT EXISTS then
# finds the column in place. A fresh install has none of these tables yet.
import os
import sys
import time

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "posthog.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

from posthog.clickhouse.client import sync_execute  # noqa: E402

PREFIX = "query-log-archive log_comment:"
DB = settings.CLICKHOUSE_DATABASE
# 0391_query_log_archive_log_comment's definitions: the stored column expires after a month.
COLUMNS = {
    "sharded_query_log_archive_v3": (
        "log_comment SimpleAggregateFunction(max, String) "
        "TTL toDateTime(initial_query_start_time) + toIntervalMonth(1) "
        "AFTER lc_estimated_bytes"
    ),
    "writable_query_log_archive_v3": "log_comment SimpleAggregateFunction(max, String) AFTER lc_estimated_bytes",
}


def log(message: str) -> None:
    print(f"{PREFIX} {message}", flush=True)


for attempt in range(1, 61):
    try:
        sync_execute("SELECT 1")
        break
    except Exception as error:  # ClickHouse may still be starting (fresh install, version upgrade)
        if "UnknownDatabase" in error.__class__.__name__ or "UNKNOWN_DATABASE" in str(error):
            log(f"database {DB} does not exist yet (fresh install), nothing to do")
            sys.exit(0)
        log(f"ClickHouse not reachable yet ({error.__class__.__name__}), attempt {attempt}/60")
        time.sleep(10)
else:
    sys.exit(f"{PREFIX} ClickHouse not reachable after 10 minutes")

params = {"db": DB, "tables": tuple(COLUMNS)}
existing = {
    row[0]
    for row in sync_execute(
        "SELECT name FROM system.tables WHERE database = %(db)s AND name IN %(tables)s", params
    )
}
with_column = {
    row[0]
    for row in sync_execute(
        "SELECT table FROM system.columns WHERE database = %(db)s AND table IN %(tables)s AND name = 'log_comment'",
        params,
    )
}
missing = [table for table in COLUMNS if table in existing and table not in with_column]
if not missing:
    log("no v3 archive table without log_comment, nothing to do")
    sys.exit(0)

for table in missing:
    sync_execute(f"ALTER TABLE {DB}.{table} ADD COLUMN IF NOT EXISTS {COLUMNS[table]}")
log(f"added log_comment to {', '.join(missing)}, so migration 0378 can create the v3 view")
