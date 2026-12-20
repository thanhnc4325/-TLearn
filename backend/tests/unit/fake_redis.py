"""Tiny in-memory stand-in for the few Redis calls the submission de-duplication uses (no network, no shared state between tests)."""


class FakeRedis:
    def __init__(self, *, broken: bool = False) -> None:
        self.kv: dict[str, str] = {}
        self.broken = broken

    async def set(self, key, value, nx=False, ex=None):  # noqa: ANN001
        if self.broken:
            raise ConnectionError("redis down")
        if nx and key in self.kv:
            return None
        self.kv[key] = value
        return True

    async def get(self, key):  # noqa: ANN001
        if self.broken:
            raise ConnectionError("redis down")
        return self.kv.get(key)

    async def delete(self, key):  # noqa: ANN001
        if self.broken:
            raise ConnectionError("redis down")
        self.kv.pop(key, None)
