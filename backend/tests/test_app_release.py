import httpx

from app.app_release import GitHubReleaseSource


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _source(handler, clock=None, ttl=3600.0):
    client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    return GitHubReleaseSource("Luissoares11/infrastructure", ttl=ttl, client=client, clock=clock or Clock())


LATEST = {"tag_name": "v0.2.0", "html_url": "https://github.com/Luissoares11/infrastructure/releases/tag/v0.2.0"}


def test_reads_the_latest_release_and_strips_the_v():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json=LATEST)

    rel = _source(handler).latest()
    assert seen == ["/repos/Luissoares11/infrastructure/releases/latest"]
    assert rel.version == "0.2.0"
    assert rel.download_url == LATEST["html_url"]


def test_answer_is_cached_until_ttl_passes():
    calls = []
    clock = Clock()

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json=LATEST)

    src = _source(handler, clock=clock, ttl=3600)
    src.latest()
    src.latest()
    assert len(calls) == 1
    clock.now += 3601
    src.latest()
    assert len(calls) == 2


def test_no_release_yet_is_unknown():
    src = _source(lambda r: httpx.Response(404, json={"message": "Not Found"}))
    assert src.latest() is None


def test_github_down_keeps_the_last_good_answer_and_does_not_retry_at_once():
    clock = Clock()
    responses = [httpx.Response(200, json=LATEST), httpx.Response(500)]
    calls = []

    def handler(request):
        calls.append(1)
        return responses.pop(0)

    src = _source(handler, clock=clock, ttl=3600)
    assert src.latest().version == "0.2.0"
    clock.now += 3601
    assert src.latest().version == "0.2.0"  # failed refresh keeps the old answer
    src.latest()
    assert len(calls) == 2  # no retry until the next ttl window


def test_network_error_is_unknown_not_a_crash():
    def handler(request):
        raise httpx.ConnectError("no route")

    assert _source(handler).latest() is None


def test_unexpected_payload_is_unknown():
    src = _source(lambda r: httpx.Response(200, json={"message": "rate limited"}))
    assert src.latest() is None
