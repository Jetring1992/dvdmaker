"""Plex Media Server client (the parts DVD Maker needs)."""

from __future__ import annotations

from typing import List, Optional

import httpx

from dvdmaker.media.base import ChapterInfo, Item, Library, Stream


class PlexServer:
    kind = "plex"

    def __init__(self, url: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self.base = url.rstrip("/")
        self.token = token
        self.client = httpx.AsyncClient(base_url=self.base, timeout=30, transport=transport,
                                        headers={"X-Plex-Token": token, "Accept": "application/json"})

    async def _get(self, path: str, **params):
        r = await self.client.get(path, params={k: v for k, v in params.items() if v is not None})
        r.raise_for_status()
        return r.json()["MediaContainer"]

    def _url(self, path: Optional[str]) -> Optional[str]:
        if not path:
            return None
        if path.startswith("http"):
            return path
        return f"{self.base}{path}{'&' if '?' in path else '?'}X-Plex-Token={self.token}"

    async def ping(self) -> str:
        c = await self._get("/")
        return f"{c.get('friendlyName', 'Plex')} {c.get('version', '')}".strip()

    async def libraries(self) -> List[Library]:
        c = await self._get("/library/sections")
        kinds = {"movie": "movies", "show": "tvshows"}
        return [Library(id=d["key"], name=d["title"], kind=kinds.get(d.get("type"), "mixed"))
                for d in c.get("Directory", [])]

    def _item(self, d: dict) -> Item:
        kind = {"movie": "movie", "show": "series", "season": "season", "episode": "episode",
                "clip": "video"}.get(d.get("type", ""), d.get("type", ""))
        media = (d.get("Media") or [{}])[0]
        part = (media.get("Part") or [{}])[0]
        audio, subs = [], []
        a_i = s_i = 0
        hdr = False
        fps = None
        for s in part.get("Stream", []):
            st = s.get("streamType")
            if st == 1:
                hdr = bool(s.get("DOVIPresent")) or (s.get("colorTrc") in ("smpte2084", "arib-std-b67"))
                fr = s.get("frameRate")
                fps = float(fr) if fr else None
            elif st == 2:
                audio.append(Stream(index=a_i, lang=s.get("languageCode") or "und",
                                    title=s.get("displayTitle") or "", channels=s.get("channels") or 2,
                                    codec=s.get("codec") or "", default=bool(s.get("default"))))
                a_i += 1
            elif st == 3 and not s.get("key"):  # embedded subtitles only; sidecar files are separate
                subs.append(Stream(index=s_i, lang=s.get("languageCode") or "und",
                                   title=s.get("displayTitle") or "", codec=s.get("codec") or "",
                                   forced=bool(s.get("forced")), default=bool(s.get("default"))))
                s_i += 1
        images = {k: self._url(d.get(src)) for k, src in
                  (("poster", "thumb"), ("backdrop", "art"), ("thumb", "thumb"))
                  if d.get(src)}
        if kind == "episode":
            images.pop("poster", None)
            if d.get("grandparentArt"):
                images["backdrop"] = self._url(d["grandparentArt"])
        for img in d.get("Image", []):
            if img.get("type") == "clearLogo":
                images["logo"] = self._url(img.get("url"))
        theme = d.get("theme") or d.get("grandparentTheme") or d.get("parentTheme")
        where = part.get("file") or ((d.get("Location") or [{}])[0].get("path"))
        folder = where.replace("\\", "/").rstrip("/").split("/")[-2 if part.get("file") else -1] if where else None
        aka = [x for x in (d.get("originalTitle"), d.get("titleSort"), folder) if x]
        return Item(
            aka=aka,
            id=str(d["ratingKey"]), kind=kind, name=d.get("title", ""), year=d.get("year"), overview=d.get("summary"),
            duration=(d.get("duration") or 0) / 1000, index=d.get("index"),
            parent_name=d.get("grandparentTitle") or d.get("parentTitle"), path=part.get("file"),
            width=media.get("width"), height=media.get("height"), hdr=hdr, fps=fps,
            audio=audio, subtitles=subs,
            chapters=[ChapterInfo(start=(c.get("startTimeOffset") or 0) / 1000, name=c.get("tag"),
                                  thumb=self._url(c.get("thumb"))) for c in d.get("Chapter", [])],
            images=images, theme_song=self._url(theme), child_count=d.get("leafCount") or d.get("childCount"),
            parent_id=str(d["parentRatingKey"]) if d.get("parentRatingKey") else None,
            grandparent_id=str(d["grandparentRatingKey"]) if d.get("grandparentRatingKey") else None,
            parent_index=d.get("parentIndex"),
        )

    async def items(self, library_id: str, search: Optional[str] = None) -> List[Item]:
        c = await self._get(f"/library/sections/{library_id}/all", title=search)
        return [self._item(d) for d in c.get("Metadata", [])]

    async def children(self, item_id: str) -> List[Item]:
        c = await self._get(f"/library/metadata/{item_id}/children")
        return [self._item(d) for d in c.get("Metadata", [])]

    async def item(self, item_id: str) -> Item:
        c = await self._get(f"/library/metadata/{item_id}", includeChapters=1)
        return self._item(c["Metadata"][0])

    async def artwork(self, item_id: str) -> List[dict]:
        """Every background and poster Plex has for the item (the alternatives in Plex's 'Edit' dialog)."""
        out: List[dict] = []
        for kind, ep in (("backdrop", "arts"), ("poster", "posters")):
            try:
                c = await self._get(f"/library/metadata/{item_id}/{ep}")
            except Exception:
                continue
            for m in c.get("Metadata", [])[:40]:
                u = self._url(m.get("thumb") or m.get("key"))
                if u and not u.startswith("metadata://"):
                    out.append({"kind": kind, "url": u, "selected": bool(m.get("selected"))})
        return out

    async def download(self, url: str, dest: str) -> str:
        async with self.client.stream("GET", url) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                async for chunk in r.aiter_bytes():
                    f.write(chunk)
        return dest

    async def tag(self, item_id: str, tag: str) -> None:
        # Plex has no free-form tags; labels are the equivalent. Setting labels replaces the
        # whole list, so the existing ones are sent back too.
        d = (await self._get(f"/library/metadata/{item_id}"))["Metadata"][0]
        labels = [lab["tag"] for lab in d.get("Label", [])]
        if tag in labels:
            return
        labels.append(tag)
        type_code = {"movie": 1, "show": 2, "season": 3, "episode": 4}.get(d.get("type"), 1)
        params = {"type": type_code, "id": item_id, "label.locked": 1}
        params.update({f"label[{i}].tag.tag": t for i, t in enumerate(labels)})
        r = await self.client.put(f"/library/sections/{d['librarySectionID']}/all", params=params)
        r.raise_for_status()

    async def find(self, title: str, year: Optional[int] = None) -> List[Item]:
        """Movies and shows whose title contains `title`, across all libraries."""
        out: List[Item] = []
        for lib in await self.libraries():
            if lib.kind not in ("movies", "tvshows", "mixed"):
                continue
            c = await self._get(f"/library/sections/{lib.id}/all", title=title)
            out += [self._item(d) for d in c.get("Metadata", [])]
        if year:
            out = [i for i in out if i.year == year] or out
        exact = [i for i in out if i.name.lower() == title.lower()]
        return exact + [i for i in out if i not in exact]

    async def collection_items(self, name: str) -> List[Item]:
        out: List[Item] = []
        for lib in await self.libraries():
            c = await self._get(f"/library/sections/{lib.id}/collections")
            for col in c.get("Metadata", []):
                if col.get("title", "").lower() == name.lower():
                    out += await self.children(str(col["ratingKey"]))
        return out
