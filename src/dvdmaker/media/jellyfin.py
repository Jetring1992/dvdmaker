"""Jellyfin and Emby. Emby's API is the ancestor of Jellyfin's, so one client
serves both; the differences are the URL prefix and a couple of field names."""

from __future__ import annotations

from typing import List, Optional

import httpx

from dvdmaker.media.base import ChapterInfo, Item, Library, Stream

TICKS = 10_000_000
FIELDS = "Path,OriginalTitle,SortName,Overview,Chapters,MediaStreams,ProductionYear,RunTimeTicks,ChildCount,Tags,ImageTags,BackdropImageTags"


class JellyfinServer:
    def __init__(self, url: str, api_key: str, kind: str = "jellyfin", user_id: Optional[str] = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.kind = kind
        base = url.rstrip("/")
        if kind == "emby" and not base.endswith("/emby"):
            base += "/emby"
        self.base = base
        self.api_key = api_key
        self.user_id = user_id
        self.client = httpx.AsyncClient(base_url=base, timeout=30, transport=transport,
                                        headers={"X-Emby-Token": api_key, "Accept": "application/json"})

    async def _get(self, path: str, **params):
        r = await self.client.get(path, params={k: v for k, v in params.items() if v is not None})
        r.raise_for_status()
        return r.json()

    async def _user(self) -> str:
        if not self.user_id:
            users = await self._get("/Users")
            admin = next((u for u in users if u.get("Policy", {}).get("IsAdministrator")), users[0])
            self.user_id = admin["Id"]
        return self.user_id

    async def ping(self) -> str:
        info = await self._get("/System/Info")
        return f"{info.get('ServerName', self.kind)} {info.get('Version', '')}".strip()

    async def libraries(self) -> List[Library]:
        uid = await self._user()
        views = await self._get(f"/Users/{uid}/Views")
        kinds = {"movies": "movies", "tvshows": "tvshows", "homevideos": "homevideos"}
        return [Library(id=v["Id"], name=v["Name"], kind=kinds.get(v.get("CollectionType", ""), "mixed"))
                for v in views.get("Items", [])]

    def _image(self, item_id: str, kind: str, index: Optional[int] = None) -> str:
        suffix = f"/{index}" if index is not None else ""
        return f"{self.base}/Items/{item_id}/Images/{kind}{suffix}?api_key={self.api_key}"

    def _item(self, d: dict) -> Item:
        kind = {"Movie": "movie", "Series": "series", "Season": "season", "Episode": "episode",
                "Video": "video"}.get(d.get("Type", ""), d.get("Type", "").lower())
        streams = d.get("MediaStreams") or []
        audio, subs, width, height, hdr, fps = [], [], None, None, False, None
        a_i = s_i = 0
        for s in streams:
            if s.get("Type") == "Video" and width is None:
                width, height = s.get("Width"), s.get("Height")
                hdr = (s.get("VideoRange") or "").upper() == "HDR" or "HDR" in (s.get("VideoRangeType") or "").upper() \
                    or (s.get("VideoRangeType") or "").upper().startswith("DOVI")
                fps = s.get("RealFrameRate") or s.get("AverageFrameRate")
            elif s.get("Type") == "Audio":
                audio.append(Stream(index=a_i, lang=s.get("Language") or "und", title=s.get("DisplayTitle") or "",
                                    channels=s.get("Channels") or 2, codec=s.get("Codec") or "",
                                    default=bool(s.get("IsDefault"))))
                a_i += 1
            elif s.get("Type") == "Subtitle":
                subs.append(Stream(index=s_i, lang=s.get("Language") or "und", title=s.get("DisplayTitle") or "",
                                   codec=s.get("Codec") or "", forced=bool(s.get("IsForced")),
                                   default=bool(s.get("IsDefault"))))
                s_i += 1
        tags = d.get("ImageTags") or {}
        images = {}
        if "Primary" in tags:
            images["poster" if kind in ("movie", "series", "season") else "thumb"] = self._image(d["Id"], "Primary")
        if "Logo" in tags:
            images["logo"] = self._image(d["Id"], "Logo")
        if "Thumb" in tags:
            images["thumb"] = self._image(d["Id"], "Thumb")
        if d.get("BackdropImageTags"):
            images["backdrop"] = self._image(d["Id"], "Backdrop", 0)
        elif d.get("ParentBackdropItemId"):
            images["backdrop"] = self._image(d["ParentBackdropItemId"], "Backdrop", 0)
        if d.get("ParentLogoItemId") and "logo" not in images:
            images["logo"] = self._image(d["ParentLogoItemId"], "Logo")
        chapters = [ChapterInfo(start=c.get("StartPositionTicks", 0) / TICKS, name=c.get("Name"),
                                thumb=self._image(d["Id"], "Chapter", i) if c.get("ImageTag") else None)
                    for i, c in enumerate(d.get("Chapters") or [])]
        where = (d.get("Path") or "").replace("\\", "/").rstrip("/")
        folder = (where.split("/")[-2] if d.get("Type") in ("Movie", "Episode") else where.split("/")[-1]) if where else None
        aka = [x for x in (d.get("OriginalTitle"), d.get("SortName"), folder) if x]
        return Item(
            aka=aka,
            id=d["Id"], kind=kind, name=d.get("Name", ""), year=d.get("ProductionYear"), overview=d.get("Overview"),
            duration=(d.get("RunTimeTicks") or 0) / TICKS, index=d.get("IndexNumber"),
            parent_name=d.get("SeriesName"), path=d.get("Path"), width=width, height=height, hdr=hdr, fps=fps,
            audio=audio, subtitles=subs, chapters=chapters, images=images, child_count=d.get("ChildCount"),
            parent_id=d.get("SeasonId") or (d.get("SeriesId") if kind == "season" else None),
            grandparent_id=d.get("SeriesId") if kind == "episode" else None,
            parent_index=d.get("ParentIndexNumber"),
        )

    async def items(self, library_id: str, search: Optional[str] = None) -> List[Item]:
        uid = await self._user()
        data = await self._get(f"/Users/{uid}/Items", ParentId=library_id, Fields=FIELDS, SearchTerm=search,
                               SortBy="SortName", Recursive="false")
        return [self._item(d) for d in data.get("Items", [])]

    async def children(self, item_id: str) -> List[Item]:
        uid = await self._user()
        data = await self._get(f"/Users/{uid}/Items", ParentId=item_id, Fields=FIELDS, SortBy="IndexNumber")
        return [self._item(d) for d in data.get("Items", [])]

    async def item(self, item_id: str) -> Item:
        uid = await self._user()
        it = self._item(await self._get(f"/Users/{uid}/Items/{item_id}"))
        try:
            themes = await self._get(f"/Items/{item_id}/ThemeSongs", UserId=uid, InheritFromParent="true")
            if themes.get("Items"):
                tid = themes["Items"][0]["Id"]
                it.theme_song = f"{self.base}/Audio/{tid}/stream?static=true&api_key={self.api_key}"
        except httpx.HTTPError:
            pass
        return it

    async def artwork(self, item_id: str) -> List[dict]:
        """The item's own backdrops and posters, then the alternatives its image providers offer."""
        out: List[dict] = []
        try:
            for im in await self._get(f"/Items/{item_id}/Images"):
                t = im.get("ImageType")
                if t in ("Backdrop", "Thumb", "Primary"):
                    out.append({"kind": "poster" if t == "Primary" else "backdrop", "selected": True,
                                "url": self._image(item_id, t, im.get("ImageIndex") if t == "Backdrop" else None)})
        except Exception:
            pass
        for t, kind in (("Backdrop", "backdrop"), ("Primary", "poster")):
            try:
                r = await self._get(f"/Items/{item_id}/RemoteImages", type=t, limit=30)
            except Exception:
                continue
            out += [{"kind": kind, "url": im["Url"], "selected": False} for im in r.get("Images", []) if im.get("Url")]
        return out

    async def download(self, url: str, dest: str) -> str:
        async with self.client.stream("GET", url) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                async for chunk in r.aiter_bytes():
                    f.write(chunk)
        return dest

    async def tag(self, item_id: str, tag: str) -> None:
        uid = await self._user()
        d = await self._get(f"/Users/{uid}/Items/{item_id}")
        tags = set(d.get("Tags") or [])
        if tag in tags:
            return
        d["Tags"] = sorted(tags | {tag})
        r = await self.client.post(f"/Items/{item_id}", json=d)
        r.raise_for_status()

    async def find(self, title: str, year: Optional[int] = None) -> List[Item]:
        uid = await self._user()
        data = await self._get(f"/Users/{uid}/Items", SearchTerm=title, Recursive="true",
                               IncludeItemTypes="Movie,Series,Video", Fields=FIELDS, Years=year)
        out = [self._item(d) for d in data.get("Items", [])]
        exact = [i for i in out if i.name.lower() == title.lower()]
        return exact + [i for i in out if i not in exact]

    async def collection_items(self, name: str) -> List[Item]:
        uid = await self._user()
        cols = await self._get(f"/Users/{uid}/Items", IncludeItemTypes="BoxSet", Recursive="true", SearchTerm=name)
        match = next((c for c in cols.get("Items", []) if c.get("Name", "").lower() == name.lower()), None)
        return await self.children(match["Id"]) if match else []
