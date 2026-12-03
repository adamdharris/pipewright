"""A fake database adapter for the tests: give it to session.open(adapter=...), so the guards and the role check run."""


class FakeDb:
    """Answers each statement from a table: the first key that the statement contains, else the default.
    engine is not "offline", so a discovery run probes the sources."""
    engine = "fake"

    def __init__(self, answers: dict | None = None, default=([], None)):
        self.answers, self.default, self.sent = answers or {}, default, []

    def send(self, stmt):
        self.sent.append(stmt)
        rows, err = next((v for k, v in self.answers.items() if k in stmt), self.default)
        return rows, err, None

    def close(self):
        pass


def on_fake(monkeypatch, fake: FakeDb) -> None:
    """Every session that a script opens is a real session on the fake adapter."""
    from pipewright import session
    real = session.open
    monkeypatch.setattr(session, "open", lambda cfg, log, **kw: real(cfg, log, adapter=fake, **kw))


ROLE = {"current_role()": ([{"account": "A", "role": "VIEWER"}], None),
        "current_secondary_roles()": ([{"secondary": '{"roles":""}'}], None)}   # the answers to the role check of a session
