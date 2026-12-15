"""Application-scoped, transactional quota warnings. No outbound delivery."""
from datetime import datetime, timezone
from sqlalchemy import select
from pydantic import BaseModel, ConfigDict, Field
from .db import BudgetSettings, BudgetNotification, Counter, Application, uid, now

class SettingsInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool
    daily_threshold: int = Field(ge=1, le=100)
    monthly_threshold: int = Field(ge=1, le=100)

def insert_for(s, table):
    if s.get_bind().dialect.name == 'postgresql':
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(table)

def settings(s, app_id):
    item = s.get(BudgetSettings, app_id)
    return {'enabled': item.enabled, 'daily_threshold': item.daily_threshold,
            'monthly_threshold': item.monthly_threshold} if item else {
            'enabled': False, 'daily_threshold': 80, 'monthly_threshold': 80}

def save_settings(s, app_id, p):
    values = p.model_dump()
    s.execute(insert_for(s, BudgetSettings).values(app_id=app_id, **values).on_conflict_do_update(
        index_elements=['app_id'], set_=values))
    s.expire_all()
    return values

def evaluate(s, app_id, dt=None, *, keys=None):
    """Evaluate accounted usage in the caller's transaction; one event per UTC window.
    A committed reservation crossing is intentional even if later reconciled.
    """
    cfg = settings(s, app_id)
    if not cfg['enabled']:
        return
    a = s.get(Application, app_id)
    if a is None or not a.enabled:
        return
    dt = dt or datetime.now(timezone.utc)
    current = [app_id+':day:'+dt.strftime('%Y%m%d'), app_id+':month:'+dt.strftime('%Y%m')]
    keys = keys or current
    # Only current windows are eligible, even if settlement crosses midnight.
    for kind, key, limit, threshold in zip(('day','month'), keys,
            (a.daily_tokens,a.monthly_tokens), (cfg['daily_threshold'],cfg['monthly_threshold'])):
        if key not in current:
            continue
        counter = s.get(Counter,key)
        used = counter.value if counter else 0
        if used * 100 < limit * threshold:
            continue
        s.execute(insert_for(s,BudgetNotification).values(id=uid(),app_id=app_id,
            window=kind,window_key=key.rsplit(':',1)[1],threshold=threshold,
            accounted_tokens=used,token_limit=limit,created=now(),read=False)
            .on_conflict_do_nothing(index_elements=['app_id','window','window_key']))

def serialize(n):
    return {k:getattr(n,k) for k in ('id','window','window_key','threshold','accounted_tokens','token_limit','created','read')}
