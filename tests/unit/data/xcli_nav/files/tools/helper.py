"""A Python helper: outlined with def and class."""


class Counter:
    def __init__(self):
        self.n = 0

    def bump(self, by=1):
        self.n += by
        return self.n


def helper(a):
    c = Counter()
    return c.bump(a)


async def fetch(url):
    return url
