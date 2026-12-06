"""Bounded acceptance heuristic; does not predict latency or guarantee speedup."""


class DraftBlockPolicy:
    def __init__(self, initial=4, mode="fixed"):
        if type(initial) is not int or not 1 <= initial <= 8:
            raise ValueError("Initial block size must be 1..8")
        if mode not in ("fixed", "adaptive"):
            raise ValueError("Unknown block policy")
        self.size, self.mode, self.good_streak = initial, mode, 0

    def choose(self, remaining):
        if type(remaining) is not int or remaining < 1:
            raise ValueError("Remaining budget must be positive")
        return min(self.size, remaining)

    def observe(self, proposed, accepted, terminal=False):
        if (type(proposed) is not int or not 1 <= proposed <= 8 or
                type(accepted) is not int or not 0 <= accepted <= proposed):
            raise ValueError("Invalid acceptance observation")
        if self.mode == "fixed":
            return "fixed"
        # EOS/budget completion provides no next-block decision and can censor acceptance.
        if terminal:
            return "terminal"
        if accepted * 2 < proposed:
            self.size = max(1, self.size // 2)
            self.good_streak = 0
            return "low_acceptance"
        if accepted * 4 >= proposed * 3:
            self.good_streak += 1
            if self.good_streak >= 2:
                self.size = min(8, self.size + 1)
                self.good_streak = 0
                return "sustained_high_acceptance"
            return "collecting_evidence"
        self.good_streak = 0
        return "hold"
