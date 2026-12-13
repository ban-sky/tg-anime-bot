from __future__ import annotations

from animebot.metadata import Metadata, MetadataResolver, parse_bangumi, parse_tmdb


class FakeClient:
    def __init__(self, result: Metadata | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.queries: list[str] = []

    async def search(self, title: str) -> Metadata | None:
        self.queries.append(title)
        if self.error is not None:
            raise self.error
        return self.result


def test_parse_bangumi_prefers_chinese_title() -> None:
    payload = {
        "data": [{"name": "Sousou no Frieren", "name_cn": "葬送的芙莉莲", "date": "2023-09-29"}]
    }
    metadata = parse_bangumi(payload)
    assert metadata == Metadata(title="葬送的芙莉莲", year=2023, source="bangumi")


def test_parse_bangumi_empty() -> None:
    assert parse_bangumi({"data": []}) is None
    assert parse_bangumi({"data": [{"name": ""}]}) is None


def test_parse_tmdb() -> None:
    payload = {"results": [{"name": "葬送的芙莉莲", "first_air_date": "2023-09-29"}]}
    assert parse_tmdb(payload) == Metadata(title="葬送的芙莉莲", year=2023, source="tmdb")


async def test_resolver_prefers_bangumi() -> None:
    bangumi = FakeClient(Metadata(title="Bangumi", source="bangumi"))
    tmdb = FakeClient(Metadata(title="TMDB", source="tmdb"))
    resolver = MetadataResolver(bangumi, tmdb)  # type: ignore[arg-type]
    assert await resolver.resolve("x") == Metadata(title="Bangumi", source="bangumi")
    assert tmdb.queries == []


async def test_resolver_falls_back_to_tmdb() -> None:
    bangumi = FakeClient(error=RuntimeError("down"))
    tmdb = FakeClient(Metadata(title="TMDB", source="tmdb"))
    resolver = MetadataResolver(bangumi, tmdb)  # type: ignore[arg-type]
    assert await resolver.resolve("x") == Metadata(title="TMDB", source="tmdb")


async def test_resolver_returns_none_when_all_fail() -> None:
    resolver = MetadataResolver(FakeClient(error=RuntimeError("down")), FakeClient())  # type: ignore[arg-type]
    assert await resolver.resolve("x") is None
    assert await resolver.resolve("  ") is None
