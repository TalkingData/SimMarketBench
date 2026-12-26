"""Single-use purchase opportunities with inclusive eligibility dates."""


class DatedDemand:
    def __init__(self, windows):
        self.windows = windows
        self.completed = set()

    def eligible(self, key, day):
        interval = self.windows.get(key)
        return interval is not None and interval[0] <= day <= interval[1] and key not in self.completed

    def fulfill(self, keys):
        # A purchase signed in the eligibility window may fulfill after it closes.
        keys = tuple(keys)
        if len(set(keys)) != len(keys) or any(k in self.completed or k not in self.windows for k in keys):
            raise ValueError("duplicate or unknown demand opportunity")
        self.completed.update(keys)
