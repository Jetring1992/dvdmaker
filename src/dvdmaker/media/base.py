"""What DVD Maker needs from a media server, whichever one it is."""

from __future__ import annotations

from typing import List, Optional, Protocol

from pydantic import BaseModel, Field


class PathMapping(BaseModel):
    server_prefix: str   # e.g. /data/movies (as the media server sees it)
    local_prefix: str    # e.g. /media/Movies (as DVD Maker sees it)

    def apply(self, path: str) -> Optional[str]:
        sp = self.server_prefix.rstrip("/")
        if path == sp or path.startswith(sp + "/"):
            return self.local_prefix.rstrip("/") + path[len(sp):]
        return None


def map_path(path: str, mappings: List[PathMapping]) -> str:
    """Longest matching prefix wins; unmapped paths are returned unchanged."""
    for m in sorted(mappings, key=lambda m: len(m.server_prefix), reverse=True):
        out = m.apply(path)
        if out is not None:
            return out
    return path


class Library(BaseModel):
    id: str
    name: str
    kind: str  # movies | tvshows | homevideos | mixed


class Stream(BaseModel):
    index: int  # index among streams of that type in the file
    lang: str = "und"
    title: str = ""
    channels: int = 2
    codec: str = ""
    forced: bool = False
    default: bool = False


class ChapterInfo(BaseModel):
    start: float
    name: Optional[str] = None
    thumb: Optional[str] = None  # URL, when the server has chapter images


class Item(BaseModel):
    id: str
    kind: str  # movie | series | season | episode | video
    name: str
    year: Optional[int] = None
    overview: Optional[str] = None
    duration: float = 0.0  # seconds
    index: Optional[int] = None  # episode or season number
    parent_name: Optional[str] = None  # series name, for seasons/episodes
    path: Optional[str] = None  # file path as the server sees it
    width: Optional[int] = None
    height: Optional[int] = None
    hdr: bool = False
    fps: Optional[float] = None
    audio: List[Stream] = Field(default_factory=list)
    subtitles: List[Stream] = Field(default_factory=list)
    chapters: List[ChapterInfo] = Field(default_factory=list)
    images: dict = Field(default_factory=dict)  # poster/backdrop/logo/thumb -> URL
    aka: List[str] = Field(default_factory=list)  # other names to search by: original/sort title, folder name
    theme_song: Optional[str] = None  # URL
    child_count: Optional[int] = None
    parent_id: Optional[str] = None       # season of an episode / show of a season
    grandparent_id: Optional[str] = None  # show of an episode
    parent_index: Optional[int] = None    # season number of an episode


class MediaServer(Protocol):
    kind: str

    async def ping(self) -> str: ...
    async def libraries(self) -> List[Library]: ...
    async def items(self, library_id: str, search: Optional[str] = None) -> List[Item]: ...
    async def children(self, item_id: str) -> List[Item]: ...
    async def item(self, item_id: str) -> Item: ...
    async def download(self, url: str, dest: str) -> str: ...
    async def tag(self, item_id: str, tag: str) -> None: ...
    async def collection_items(self, name: str) -> List[Item]: ...
    async def find(self, title: str, year: Optional[int] = None) -> List[Item]: ...
