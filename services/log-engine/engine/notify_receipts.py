"""Track transport acceptance and carrier receipts without retaining message bodies or recipients."""
import datetime as dt
import json
import os
import bot_signatures
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_notify_receipts(
 category TEXT NOT NULL, delivery_id INTEGER NOT NULL, details TEXT NOT NULL,
 PRIMARY KEY(category, delivery_id));
"""
NAMES = {"wecom":"企业微信", "dingtalk":"钉钉", "feishu":"飞书", "email":"邮件", "aliyun-sms":"阿里云短信"}
CN = dt.timezone(dt.timedelta(hours=8))


def readiness(kind):
    import ops
    required = {
        **{k:[v] for k,v in ops.CHANNEL_URL.items()},
        "email":["RD_SMTP_SSL_HOST","RD_SMTP_FROM","RD_SMTP_TO"],
        "aliyun-sms":["RD_ALI_SMS_"+s for s in ("ACCESS_KEY_ID","ACCESS_KEY_SECRET","PHONE","SIGN","TEMPLATE")]
    }.get(kind, [])
    missing = []
    for key in required:
        try:
            value = os.environ.get(key, "") if kind == "email" else ops.secret_setting(key)
            if not value.strip():
                missing.append(key)
                continue
            if kind in ops.CHANNEL_URL:
                ops.validated_server_endpoint(value,os.environ.get("RD_NOTIFY_LOOPBACK_HTTP")=="1")
        except (ops.Problem, ValueError):
            missing.append(key)
    if kind in bot_signatures.KEY_FILES:
        try:bot_signatures.signing_key(kind)
        except ValueError:missing.append(bot_signatures.KEY_FILES[kind])
    if kind == "email":
        try:
            if not 1<=int(os.environ.get("RD_SMTP_SSL_PORT","465"))<=65535: raise ValueError()
        except ValueError:
            missing.append("RD_SMTP_SSL_PORT")
        if os.environ.get("RD_SMTP_USER"):
            try:
                file=os.environ["RD_SMTP_PASSWORD_FILE"]
                if not Path(file).read_text().strip():raise ValueError()
            except (KeyError,OSError,ValueError):
                missing.append("RD_SMTP_PASSWORD_FILE")
    return {"kind":kind,"name":NAMES.get(kind,kind),"ready":not missing,"missing":missing}


def load(db,category,delivery):
    row=db.execute("SELECT details FROM rd_notify_receipts WHERE category=? AND delivery_id=?", (category,delivery)).fetchone()
    return json.loads(row[0]) if row else None


def save(db, category, delivery, receipt):
    db.execute("""INSERT INTO rd_notify_receipts VALUES(?,?,?) ON CONFLICT(category,delivery_id)
        DO UPDATE SET details=excluded.details""",(category,delivery,json.dumps(receipt)))


def lookup_sms(db, category, delivery, actor):
    import ops
    ops.require_admin(actor)
    if category == "incident":
        row=ops.one(db,"""SELECT d.kind,i.store_id AS target FROM ops_deliveries d JOIN ops_incidents i
            ON i.id=d.incident_id WHERE d.id=?""",[delivery])
        ops.visible_object(db,"rdlog_stores",row["target"],actor)
    elif category == "agent_offline":
        row=ops.one(db,"""SELECT d.kind,o.agent_id AS target FROM ops_agent_messages d JOIN ops_agent_outages o
            ON o.id=d.outage_id WHERE d.id=?""",[delivery])
        ops.visible_object(db,"ops_agents",row["target"],actor)
    else:
        raise ops.Problem(400,"invalid_delivery_category")
    cached=load(db,category,delivery)
    if row["kind"]!="aliyun-sms" or not cached or not cached.get("biz_id"):
        raise ops.Problem(409,"sms_acceptance_receipt_unavailable")
    if cached["stage"] in ("carrier_delivered","carrier_failed"):return cached
    if cached["source"]!=("loopback" if os.environ.get("RD_ALI_SMS_LOOPBACK_ORIGIN") else "provider"):
        raise ops.Problem(409,"sms_receipt_environment_changed")
    phone=ops.secret_setting("RD_ALI_SMS_PHONE")
    if not phone or not phone.lstrip("+").isdigit():raise ops.Problem(409,"single_configured_phone_required")
    if getattr(db, "in_transaction", False):
        db.commit()
    result=ops.sms_call("QuerySendDetails",{"PhoneNumber":phone,"BizId":cached["biz_id"],
        "SendDate":cached["send_date"],"PageSize":"50","CurrentPage":"1"})
    wrapper=result.get("SmsSendDetailDTOs",{})
    records=wrapper.get("SmsSendDetailDTO",[]) if isinstance(wrapper,dict) else None
    if not isinstance(records,list) or any(not isinstance(i,dict) for i in records):
        raise ops.Problem(502,"invalid_sms_detail_response")
    matches=[v for v in records if v.get("OutId")==cached["out_id"] and v.get("PhoneNum")==phone]
    stage="awaiting_carrier"
    if matches:
        statuses={1:"awaiting_carrier",2:"carrier_failed",3:"carrier_delivered"}
        if len(matches)!=1 or type(matches[0].get("SendStatus")) is not int or matches[0]["SendStatus"] not in statuses:
            raise ops.Problem(502,"ambiguous_sms_receipt")
        stage=statuses[matches[0]["SendStatus"]]
    updated={**cached,"stage":stage,"lookup_request_id":str(result.get("RequestId",""))[:160],
             "checked_at":int(dt.datetime.now(dt.timezone.utc).timestamp())}
    if (records or result.get("TotalCount") not in (None,0,"0")) and not matches:
        raise ops.Problem(502,"sms_receipt_mismatch")
    db.execute("""UPDATE rd_notify_receipts SET details=? WHERE category=? AND delivery_id=?
        AND json_extract(details,'$.stage') NOT IN ('carrier_delivered','carrier_failed')""",
        (json.dumps(updated),category,delivery))
    return load(db,category,delivery)
