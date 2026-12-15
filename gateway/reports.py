"""Bounded deterministic report snapshots and best-effort in-process scheduling."""
import asyncio
import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update, func
from .db import Application, ReportSettings, ClientReport, BudgetNotification, uid, now
from .analytics import AnalyticsError, build_usage
from .recommendations import recommend
from .budget_notifications import insert_for, serialize

UTC = timezone.utc
RETRY_SECONDS = 300
BACKLOG_SECONDS = 60
GRACE_SECONDS = 180
MAX_REPORTS = 60
MAX_REPORT_BYTES = 256 * 1024
MAX_DUE_PER_TICK = 10
log = logging.getLogger('gateway')


def zone(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        # Windows may not have an IANA database. These fixed-offset zones are
        # sufficient for the local project without adding a dependency.
        if name == 'UTC': return UTC
        if name == 'Asia/Kolkata': return timezone(timedelta(hours=5, minutes=30), name)
        raise ValueError('Timezone unavailable; use UTC or Asia/Kolkata, or install IANA tzdata') from None


class SettingsInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool
    frequency: Literal['daily','weekly','fortnightly','monthly']
    local_time: str = Field(pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
    timezone: str = Field(min_length=1,max_length=64)

    @field_validator('timezone')
    @classmethod
    def valid_zone(cls, value):
        zone(value)
        return value


def stamp(dt):
    return dt.astimezone(UTC).isoformat(timespec='seconds')


def next_slot(cfg, after):
    """Strictly after supplied instant. Monday/alternate Monday/first of month.
    Skip nonexistent DST wall times; use first occurrence of repeated times.
    """
    tz=zone(cfg['timezone']); first=after.astimezone(tz).date()
    clock=time.fromisoformat(cfg['local_time'])
    for offset in range(370):
        d=first+timedelta(days=offset); f=cfg['frequency']
        if f=='weekly' and d.weekday()!=0: continue
        if f=='fortnightly' and (d-date(1970,1,5)).days%14: continue
        if f=='monthly' and d.day!=1: continue
        local=datetime.combine(d,clock,tzinfo=tz).replace(fold=0)
        candidate=local.astimezone(UTC)
        if candidate.astimezone(tz).replace(tzinfo=None)!=local.replace(tzinfo=None): continue
        if candidate>after: return candidate
    raise ValueError('No upcoming schedule slot')


def report_period(frequency, slot):
    """Complete UTC days only, relative to scheduled instant."""
    end=slot.astimezone(UTC).date()
    if frequency=='monthly':
        end=end.replace(day=1)
        return (end-timedelta(days=1)).replace(day=1),end
    return end-timedelta(days={'daily':1,'weekly':7,'fortnightly':14}[frequency]),end


def settings(s, app_id):
    x=s.get(ReportSettings,app_id)
    if x is None:
        return dict(enabled=False,frequency='weekly',local_time='09:00',timezone='UTC',next_run=None,last_run=None,last_result=None)
    return {k:getattr(x,k) for k in ('enabled','frequency','local_time','timezone','next_run','last_run','last_result')}


def save_settings(s,app_id,p,dt=None):
    dt=dt or datetime.now(UTC); values=p.model_dump()
    values.update(revision=uid(),next_run=stamp(next_slot(values,dt)) if p.enabled else None)
    s.execute(insert_for(s,ReportSettings).values(app_id=app_id,**values).on_conflict_do_update(index_elements=['app_id'],set_=values))
    s.expire_all()
    return settings(s,app_id)


def metadata(x):
    return {k:getattr(x,k) for k in ('id','source','period_start','period_end','scheduled_for','created')}


def detail(x):
    return {**metadata(x),'report':json.loads(x.payload)}


def create_report(s,app,start,end,source='manual',slot=None):
    key='manual:'+start.isoformat()+':'+end.isoformat() if source=='manual' else 'scheduled:'+stamp(slot)
    previous=s.scalar(select(ClientReport).where(ClientReport.app_id==app.id,ClientReport.dedup_key==key))
    if previous: return previous
    if s.scalar(select(func.count()).select_from(ClientReport).where(ClientReport.app_id==app.id))>=MAX_REPORTS:
        raise AnalyticsError('Report history full; delete an owned report before generating another')
    usage=build_usage(s,app,start,end,True)
    warnings=s.scalars(select(BudgetNotification).where(BudgetNotification.app_id==app.id,
        BudgetNotification.created>=start.isoformat(),BudgetNotification.created<end.isoformat()).order_by(BudgetNotification.created,BudgetNotification.id).limit(65)).all()
    if len(warnings)>64:
        raise AnalyticsError('Too many warning records; narrow the reporting period')
    payload={'schema_version':1,'llm_calls':0,'analytics':usage,
        'recommendations':recommend(usage,cache_enabled=app.cache),
        'budget_warnings':[serialize(n) for n in warnings],
        'notes':['Warnings selected by creation UTC date; quota snapshot and recommendation quota pressure are current at generation, not historical.','Stored snapshots are immutable; late-arriving telemetry is not reflected.','All report sections included.']}
    raw=json.dumps(payload,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    if len(raw.encode('utf-8'))>MAX_REPORT_BYTES:
        raise AnalyticsError('Report exceeds storage size limit; narrow the reporting period')
    x=ClientReport(app_id=app.id,source=source,dedup_key=key,period_start=start.isoformat(),period_end=end.isoformat(),scheduled_for=stamp(slot) if slot else None,payload=raw)
    s.add(x);s.flush();return x


def lock_history(s, app_id):
    # Serialize manual generation/deletion with scheduler on the settings row,
    # even before the client has opted into scheduling.
    s.execute(insert_for(s,ReportSettings).values(app_id=app_id,enabled=False,frequency='weekly',local_time='09:00',timezone='UTC',revision=uid()).on_conflict_do_nothing(index_elements=['app_id']))
    s.execute(update(ReportSettings).where(ReportSettings.app_id==app_id).values(revision=ReportSettings.revision))


def run_due(Session,dt=None):
    dt=dt or datetime.now(UTC)
    with Session() as s:
        due=s.execute(select(ReportSettings.app_id,ReportSettings.revision,ReportSettings.next_run).where(
            ReportSettings.enabled==True,ReportSettings.next_run<=stamp(dt)).order_by(ReportSettings.next_run,ReportSettings.app_id).limit(MAX_DUE_PER_TICK)).all()
    generated=0
    for app_id,rev,slot_str in due:
        try:
            with Session.begin() as s:
                x=s.get(ReportSettings,app_id)
                if not x or not x.enabled or x.revision!=rev or x.next_run!=slot_str: continue
                cfg=settings(s,app_id); slot=datetime.fromisoformat(slot_str)
                # CAS claims the slot and locks the row until report commit.
                result=s.execute(update(ReportSettings).where(ReportSettings.app_id==app_id,ReportSettings.enabled==True,ReportSettings.revision==rev,ReportSettings.next_run==slot_str).values(next_run=stamp(next_slot(cfg,dt)),last_run=stamp(dt),last_result='skipped')).rowcount
                if result!=1: continue
                a=s.get(Application,app_id)
                if not a or not a.enabled or (dt-slot).total_seconds()>GRACE_SECONDS: continue
                try:
                    start,end=report_period(cfg['frequency'],slot)
                    create_report(s,a,start,end,'scheduled',slot)
                except AnalyticsError:
                    x.last_result='report_limit';continue
                x.last_result='generated'
            generated+=1
        except Exception as exc:
            log.warning('Scheduled report failed (%s)',type(exc).__name__)
    return generated


def scan(Session):
    run_due(Session)
    with Session() as s:
        next_run=s.scalar(select(func.min(ReportSettings.next_run)).where(ReportSettings.enabled==True))
    if next_run is None: return None
    delay=(datetime.fromisoformat(next_run)-datetime.now(UTC)).total_seconds()
    return delay if delay>0 else BACKLOG_SECONDS


async def scheduler(Session,stop,wake):
    # No idle polling: a successful settings update wakes this process, and
    # startup reloads persisted next-run values. V1 uses one scheduler process.
    delay=1.0
    while not stop.is_set():
        try:
            if delay is None: await wake.wait()
            else: await asyncio.wait_for(wake.wait(),timeout=delay)
        except asyncio.TimeoutError: pass
        wake.clear()
        if stop.is_set(): break
        try: delay=await asyncio.to_thread(scan,Session)
        except Exception as exc:
            log.warning('Report scheduler scan failed (%s)',type(exc).__name__)
            delay=RETRY_SECONDS
