"""V2.1 participant-facing CRM reports for the V2.0 restaurant software market."""
from benchmarks import restaurant_saas_v2_market as previous
from marketing_sim.sampling import stream


VERSION = previous.VERSION
ROUNDS = previous.ROUNDS
OPERATING_DAYS = previous.OPERATING_DAYS
CLEARING_ROUNDS = previous.CLEARING_ROUNDS
InvalidAction = previous.InvalidAction


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        super().__init__(seed, version)
        reporter = stream(seed, "restaurant-saas", "public-crm-v21")
        accounts = previous.base.N_ACCOUNTS
        self.reply_threshold = reporter.uniform(.12, .32, (accounts, len(previous.ROLES)))
        self.reply_reserve = reporter.uniform(.06, .20, (accounts, len(previous.ROLES)))
        self.scheduling_reply = reporter.random(accounts)

    def _signal(self, i, account, role):
        if role == previous.ROLES.index("finance"):
            if account["trial_result"] == "passed":
                return "support"
            if account["trial_result"] == "blocked":
                return "concern"
        interest = account["interest"][role]
        if interest >= self.reply_threshold[i, role]:
            return "support"
        if interest <= self.reply_threshold[i, role] - self.reply_reserve[i, role]:
            return "concern"
        return "unconfirmed"

    def observe(self):
        view = super().observe()
        for name, card in view["leads"].items():
            preference = card["launch_preference"]
            choice = self.scheduling_reply[int(name[1:])]
            if preference is None or choice < .22:
                card["launch_preference"] = None
            elif choice < .34:
                card["launch_preference"] = "flexible" if preference == "tight" else "tight"
        return view
