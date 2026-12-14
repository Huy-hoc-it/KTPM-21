from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017 - Python 3.10


# Cac cot thoi gian cua Pha 1 luu UTC khong kem mui gio.
def to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)
