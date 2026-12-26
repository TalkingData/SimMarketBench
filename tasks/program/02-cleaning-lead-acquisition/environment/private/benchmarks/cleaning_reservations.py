"""Map district service contracts and pay schedules onto the shared reservation calendar."""
from collections.abc import Mapping

from benchmarks.cleaning_market_v33 import HOURS, MATERIAL, RATE, REGIONS
from marketing_sim.reservations import ReservationBook


class _Utilization(Mapping):
    """Legacy roster reports read masks for shared shifts and unit counts for hired shifts."""

    def __init__(self, book, shared):
        self.book = book
        self.shared = shared

    def __getitem__(self, key):
        mask = self.book.occupied[key]
        return mask if self.shared else mask.bit_count()

    def __iter__(self):
        # Shared shift keys start with the operator ID; hired shifts start with the region.
        return (key for key in self.book.occupied if isinstance(key[0], int) == self.shared)

    def __len__(self):
        return sum(1 for _ in self)


class CleaningReservations:
    def setup_reservations(self):
        self.reservations = ReservationBook(8, self.external)
        self.external = self.reservations.blocked
        self.orders = self.reservations.pending
        self.active = self.reservations.claims
        self.shared_clean = _Utilization(self.reservations, shared=True)
        self.load = _Utilization(self.reservations, shared=False)

    def _placement(self, owner, region, date, service, channel, block, plan, peer):
        units = HOURS[service]
        district = REGIONS.index(region)
        pay = plan["pay"]
        for worker in range(3):
            if service != "ac" and (worker + self.seed + district) % 4 == 0:
                continue
            site = self.reserved.get((owner, region, date))
            if worker == 0 and site is not None and (channel != "community" or block != site):
                continue
            key = owner, region, date, worker
            occupied = self.external[key] | self.shared_clean[key]
            transfer = int(bool(occupied) and self.shared_last.get(key) != block)
            slot = self.reservations.first_available(key, units, start_at=self.shared_clean[key].bit_length(),
                                                     setup=transfer, interrupted_setup=1)
            if slot is not None:
                rate = 1600 + pay * 180
                if owner == 0:
                    premium = self.transfer[region, (date - 1) // 28]
                    rate += premium // 3 if channel == "community" else premium
                return "shared", slot, slot.length * rate

        for source, count in (("core", 18), ("partner", 12), ("flex", 3)):
            for worker in range(count):
                key = region, date, source, worker
                incumbent = self.district.get(key)
                if incumbent != owner:
                    if source != "flex" or incumbent is not None:
                        continue
                    outside = (date * 17 + worker * 13 + district * 7 + self.seed) % 11
                    if pay + (channel == "community") + outside / 9 < peer["pay"] + 0.42:
                        continue
                if service != "ac" and (worker + self.seed + district) % 4 == 0:
                    continue
                transfer = int(self.load[key] > 0 and self.district.get(("block", key)) != block)
                slot = self.reservations.first_available(key, units, start_at=self.load[key], setup=transfer)
                if slot is not None:
                    rate = {"core": 550 + pay * 180, "partner": 800, "flex": RATE[pay]}[source]
                    return source, slot, slot.length * rate
        return None

    def _record_stop(self, owner, source, slot, block):
        if source == "shared":
            self.shared_last[slot.resource] = block
        else:
            self.district["block", slot.resource] = block
            self.district[slot.resource] = owner

    def technician(self, a, r, date, service, ch, block, p, peer, book=False):
        placement = self._placement(a, r, date, service, ch, block, p, peer)
        if placement is None:
            return None
        source, slot, wage = placement
        if book:
            if not self.reservations.reserve_interval(slot):
                return None
            self._record_stop(a, source, slot, block)
        return source, wage

    def schedule(self, a, r, h, s, ch, price, d, earliest, latest, p, other, rng, report, window="any"):
        block = self.homes[r][h][3]
        for date in range(earliest, latest + 1):
            weekend = date % 7 in (0, 6)
            if (window == "weekday" and weekend) or (window == "weekend" and not weekend):
                continue
            if weekend and date > d + 1 and h % 100 >= p["early"]:
                continue
            placement = self._placement(a, r, date, s, ch, block, p, other)
            if placement is None:
                continue
            source, slot, wage = placement
            fee = price * {"platform": 10, "voucher": 8, "community": 4, "crm": 0}[ch] // 100
            cost = MATERIAL[s] + wage + fee
            key = f"{a}/{r}/{h}/{d}/{date}"
            draw = ((h * 31 + d * 71 + date * 17 + self.seed) % 999) / 999
            row = (a, r, h, s, ch, price, key, cost, source, wage, fee, draw)
            if not self.reservations.reserve(key, (r, h), date, slot, row,
                                             authorize=lambda: self.wallet[a].hold(key, cost)):
                return False
            self._record_stop(a, source, slot, block)
            if a == 0:
                report["booked_" + ch] += 1
                report["booked_" + s] += 1
            return True
        if a == 0:
            report["no_slot_" + ch] += 1
        return False
