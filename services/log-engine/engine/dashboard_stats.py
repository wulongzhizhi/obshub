"""Per-library ingress totals for the last hour, using the server's receipt clock."""
import datetime
import os
import time
from zoneinfo import ZoneInfo
import logdata

MYSQL_SCHEMA="""
CREATE TABLE IF NOT EXISTS rd_ingest_minutes(
 store_id INTEGER NOT NULL REFERENCES rdlog_stores(id), minute INTEGER NOT NULL, accepted INTEGER NOT NULL,
 PRIMARY KEY(store_id,minute)
);
CREATE INDEX IF NOT EXISTS rd_ingest_minutes_time ON rd_ingest_minutes(minute);
"""

SCHEMA=MYSQL_SCHEMA+"""
CREATE TRIGGER IF NOT EXISTS rd_ingest_minutes_update AFTER UPDATE OF accepted ON rdlog_usage
WHEN NEW.accepted>OLD.accepted BEGIN
 INSERT INTO rd_ingest_minutes(store_id,minute,accepted) VALUES(NEW.store_id,unixepoch()/60,NEW.accepted-OLD.accepted)
 ON CONFLICT(store_id,minute) DO UPDATE SET accepted=accepted+excluded.accepted;
END;
"""

def install_mysql(db):
    db.executescript(MYSQL_SCHEMA)
    db.execute_native("""CREATE TRIGGER IF NOT EXISTS rd_ingest_minutes_update AFTER UPDATE ON rdlog_usage
        FOR EACH ROW BEGIN IF COALESCE(@yxl_importing,0)=0 AND NEW.accepted>OLD.accepted THEN
          INSERT INTO rd_ingest_minutes(store_id,minute,accepted)
          VALUES(NEW.store_id,FLOOR(UNIX_TIMESTAMP()/60),NEW.accepted-OLD.accepted)
          ON DUPLICATE KEY UPDATE accepted=accepted+VALUES(accepted);
        END IF; END""")

def local_day_bounds():
    zone = ZoneInfo(os.environ.get("RD_DASHBOARD_TIMEZONE", "Asia/Shanghai"))
    today = datetime.datetime.now(zone).date()
    def midnight_utc(day):
        local_time = datetime.datetime.combine(day, datetime.time.min, tzinfo=zone)
        return local_time.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return zone.key, [midnight_utc(today), midnight_utc(today + datetime.timedelta(days=1))]


def add_counts(db,actor,stats):
    clause,params=logdata.scope_clause(actor)
    minute=int(time.time())//60
    counts={key:int(count) for key,count in db.execute(
        "SELECT m.minute,sum(m.accepted) FROM rd_ingest_minutes m JOIN rdlog_stores s ON s.id=m.store_id "
        "WHERE m.minute BETWEEN ? AND ? AND "+clause+" GROUP BY m.minute",[minute-59,minute,*params])}
    zone_key, bounds = local_day_bounds()
    zone = ZoneInfo(zone_key)
    # 优化（yxl-0.019-ha-rc.1）：每分钟接收速率按 RD_DASHBOARD_TIMEZONE（默认 Asia/Shanghai）输出 label，并附带毫秒 ts 供前端按本地时区渲染
    def label(n):
        return datetime.datetime.fromtimestamp(n*60, zone).strftime("%H:%M")
    stats["ingress_minutes"]=[{"label":label(n),"epoch_minute":n,"ts":n*60000,"count":counts.get(n,0)} for n in range(minute-59,minute+1)]
    stats["last_minute_events"]=counts.get(minute,0)
    stats["events_today_utc"]=stats["series"][-1]["count"]
    stats["day_timezone"] = zone_key
    # 优化说明（yxl-0.011-ha-rc.1）：若已在 indexed_stats 单次 ES 聚合中合并算出今日计数，直接复用，避免二次全集群扫描。
    if stats.get("event_counts_source") == "elasticsearch":
        if stats.get("events_today_local") is not None:
            return
        import pilot_search

        result = pilot_search.scoped_documents(
            db, actor, {}, {"size": 0, "track_total_hits": False, "aggs": {
                "today": {"filter": {"range": {"ts": {"gte": bounds[0], "lt": bounds[1]}}}},
            }},
        )
        stats["events_today_local"] = (0 if "aggregations" not in result and result.get("_shards", {}).get("total") == 0
                                       else result["aggregations"]["today"]["doc_count"])
    else:
        stats["events_today_local"] = db.execute(
            "SELECT count(*) FROM rdlog_events e JOIN rdlog_stores s ON s.id=e.store_id "
            "WHERE e.ts>=? AND e.ts<? AND " + clause, [*bounds, *params]).fetchone()[0]
