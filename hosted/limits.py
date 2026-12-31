"""Small in-memory limits. One replica owns every workspace, so no shared store."""

import time
from collections import OrderedDict, deque
from ipaddress import ip_address, ip_network


class Bucket:
    def __init__(self, rate: float, burst: int, clock=time.monotonic):
        self.rate, self.burst, self.clock = rate, burst, clock
        self.level, self.updated = float(burst), clock()

    def take(self) -> bool:
        now = self.clock()
        self.level = min(self.burst, self.level + (now - self.updated) * self.rate)
        self.updated = now
        if self.level < 1:
            return False
        self.level -= 1
        return True


class Starts:
    """Limit new workspaces per client address and in total over one window."""

    CLIENTS = 5000

    def __init__(self, per_client, total, window, clock=time.monotonic):
        self.per_client, self.total, self.window = per_client, total, window
        self.clock = clock
        self.all: deque[float] = deque()
        self.clients: OrderedDict[str, deque[float]] = OrderedDict()

    def wait(self, client: str) -> int:
        """Seconds until another start is allowed, or zero."""
        now, waits = self.clock(), [0.0]
        for times, limit in (
            (self.all, self.total),
            (self.clients.get(client, deque()), self.per_client),
        ):
            while times and now - times[0] >= self.window:
                times.popleft()
            if len(times) >= limit:
                waits.append(self.window - (now - times[0]))
        return int(max(waits)) + 1 if max(waits) else 0

    def record(self, client: str) -> float:
        """Count a start now. The result can be passed to `withdraw`."""
        now = self.clock()
        self.all.append(now)
        self.clients.setdefault(client, deque()).append(now)
        self.clients.move_to_end(client)
        while len(self.clients) > self.CLIENTS:
            self.clients.popitem(last=False)
        return now

    def withdraw(self, client: str, recorded: float):
        """Return a counted start that opened no workspace."""
        for times in (self.all, self.clients.get(client, deque())):
            if recorded in times:
                times.remove(recorded)


def client_key(address: str) -> str:
    """Group IPv6 by /64, because one household or host controls the whole range."""
    try:
        ip = ip_address(address.strip())
    except ValueError:
        return "unknown"
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ip_network((ip, 64), strict=False))
    return str(ip)
