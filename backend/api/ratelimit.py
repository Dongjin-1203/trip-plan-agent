"""DB 기반 요청 횟수 제한. 카운터가 DB에 있어서 Cloud Run 인스턴스가 여러 개여도 함께 센다."""
import ipaddress
import math
import random
import time
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from api import settings
from api.db import RateCounter, utcnow


DAY = 86400
KST_OFFSET = 9 * 3600  # 한국 시간은 UTC+9이고 서머타임이 없다


class RateLimited(Exception):
    def __init__(self, retry_after: int, scope: str | None = None):
        super().__init__("rate limited")
        self.retry_after = retry_after
        self.scope = scope  # 하루 상한의 종류: "ip" 또는 "service". 기존 사용자별·IP별 제한은 None


def _hit(db: Session, key: str, window_seconds: int) -> tuple[int, int]:
    """key의 현재 시간 창 카운터를 1 올리고 (현재 횟수, 창이 끝날 때까지 남은 초)를 돌려준다."""
    now = time.time()
    window = int(now // window_seconds)
    retry_after = max(1, int((window + 1) * window_seconds - now))
    insert = postgresql.insert if db.get_bind().dialect.name == "postgresql" else sqlite.insert
    expires = utcnow() + timedelta(seconds=retry_after + 60)
    stmt = (
        insert(RateCounter)
        .values(key=f"{key}:{window}", count=1, expires_at=expires)
        .on_conflict_do_update(index_elements=["key"], set_={"count": RateCounter.__table__.c.count + 1})
        .returning(RateCounter.__table__.c.count)
    )
    count = db.execute(stmt).scalar_one()
    db.commit()
    return count, retry_after


def check(db: Session, client_id: str, ip: str) -> None:
    """요청 한 번을 센다. 한도를 넘으면 RateLimited. 넘은 요청은 이후 단계의 카운터를 올리지 않는다."""
    rules = [
        (f"ip:{ip}:m", 60, settings.IP_RATE_LIMIT_PER_MINUTE),
        (f"c:{client_id}:m", 60, settings.RATE_LIMIT_PER_MINUTE),
        (f"c:{client_id}:d", 86400, settings.RATE_LIMIT_PER_DAY),
    ]
    for key, window_seconds, limit in rules:
        count, retry_after = _hit(db, key, window_seconds)
        if count > limit:
            raise RateLimited(retry_after)
    if random.random() < 0.02:  # 가끔 만료된 카운터를 정리한다
        db.execute(delete(RateCounter).where(RateCounter.expires_at < utcnow()))
        db.commit()


def public_ip(value: str) -> str:
    """인터넷 접속자의 주소로 쓸 수 있는 IP면 그대로, 아니면(없음·형식 오류·사설·루프백 등) 빈 문자열."""
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return ""
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return str(addr) if addr.is_global else ""


def daily_ip_unit(ip: str) -> str:
    """IP별 하루 제한에서 한 곳으로 셀 단위. IPv4는 주소 하나, IPv6는 앞 64비트(/64)다.
    IPv6는 보통 회선 하나에 /64가 통째로 배정되고 기기가 그 안에서 주소를 바꿔 쓰므로, /64가 IPv4 주소 하나에 해당한다.
    주소를 알 수 없으면 제한에서 빼지 않고 모두 "unknown" 하나로 합쳐 센다."""
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return "unknown"
    if addr.version == 6:
        if addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network((int(addr), 64), strict=False))
    return str(addr)


def _take(db: Session, key: str, limit: int, expires) -> bool:
    """횟수가 남아 있으면 1을 더하고 True. 확인과 증가를 SQL 한 문장으로 처리해 동시 요청에도 상한을 넘기지 않는다. 커밋은 호출자가 한다."""
    if limit <= 0:
        return False
    insert = postgresql.insert if db.get_bind().dialect.name == "postgresql" else sqlite.insert
    count = RateCounter.__table__.c.count
    stmt = (
        insert(RateCounter)
        .values(key=key, count=1, expires_at=expires)
        .on_conflict_do_update(index_elements=["key"], set_={"count": count + 1}, where=count < limit)
        .returning(count)
    )
    return db.execute(stmt).scalar_one_or_none() is not None  # 상한에 닿으면 행을 바꾸지 않아 결과가 없다


def check_daily(db: Session, ip: str) -> None:
    """한국 시간 자정에 초기화되는 하루 상한(IP별, 서비스 전체)을 센다. 넘으면 RateLimited.
    두 횟수를 한 트랜잭션에서 올리므로, 어느 한쪽에서 막힌 요청은 둘 다 소모하지 않는다."""
    now = time.time() + KST_OFFSET
    day = int(now // DAY)
    retry_after = max(1, math.ceil((day + 1) * DAY - now))
    expires = utcnow() + timedelta(seconds=retry_after + 60)
    rules = [  # 순서를 바꾸지 않는다(모든 요청이 같은 순서로 행을 잠가야 교착이 없다)
        ("ip", f"ip-kst-day:{daily_ip_unit(ip)}:{day}", settings.IP_RATE_LIMIT_PER_DAY),
        ("service", f"service:kst-day:{day}", settings.SERVICE_RATE_LIMIT_PER_DAY),
    ]
    for scope, key, limit in rules:
        if not _take(db, key, limit, expires):
            db.rollback()
            raise RateLimited(retry_after, scope)
    db.commit()
