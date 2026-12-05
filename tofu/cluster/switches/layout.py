from dataclasses import dataclass, field


@dataclass
class State:
    ports: int
    vlans: dict = field(default_factory=dict)  # vid -> (frozenset tagged, frozenset untagged)
    pvid: dict = field(default_factory=dict)   # port -> vid
    lags: list = field(default_factory=list)   # [frozenset ports]

    def mode(self, vid, port):
        tagged, untagged = self.vlans.get(vid, (frozenset(), frozenset()))
        return "t" if port in tagged else "u" if port in untagged else None

    def lag_set(self):
        return {frozenset(g) for g in self.lags}
