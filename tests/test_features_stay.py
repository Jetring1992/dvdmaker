"""Features that must stay. The owner's rule (see CLAUDE.md): nothing is removed or hidden
without telling them exactly what and getting their approval. If a test here fails, something
was lost by accident: put it back. Don't edit these lists to make a test pass without approval."""

import re
from pathlib import Path

UI = (Path(__file__).parent.parent / "src" / "dvdmaker" / "ui.html").read_text()

# every control on the page, by id
CONTROLS = [
    'movieQuality', 'mqText',
    'bgFile', 'bgMsg', 'bgUrl', 'customNote',
    'dArt', 'dBase', 'dCont', 'dFor',
    'dImg', 'dKept', 'dMeta', 'dMsg',
    'dName', 'dOverview', 'dPages', 'dPanel',
    'dResults', 'dSaveMsg', 'dSearch', 'dSeason',
    'dSeasonWrap', 'dTitle', 'designLine', 'dfCard',
    'dfMsg', 'dlHint', 'driveSel', 'encPills',
    'epPick', 'gpuList', 'hwNotes', 'isos',
    'items', 'jobBadge', 'jobs', 'label',
    'libCard', 'libTabs', 'libVis', 'logBox',
    'logFind', 'logFollow', 'logLevel', 'makeMsg',
    'maps', 'menuBtn', 'mixBadge', 'mixMsg',
    'mixSwitch', 'musicFile', 'musicMsg', 'navSettings',
    'navStatus', 'noServer', 'notifyMsg', 'pAfterMovie',
    'pAudio', 'pBalance', 'pBuild', 'pTest', 'pCount',
    'pCustom', 'pDiscCtl', 'pDiscs', 'pInsert',
    'pInter', 'pInterWrap', 'pMsg', 'pSubs',
    'pSubsOn', 'pTemplate', 'pTitle', 'planBox',
    'planEmpty', 'previewOut', 'prioWrap', 'saveMsg',
    'scrim', 'search', 'season', 'seasonWrap',
    'serverList', 'serverPick', 'srvErr', 'srvKind',
    'srvToken', 'srvUrl', 'stats', 'storage',
    'tasks', 'toasts', 'tokHelp', 'tokLabel',
    'tplDesc', 'viewTitle',
]

# every page in the sidebar
PAGES = ['designer', 'disc', 'library', 'logs', 'planner', 'queue', 'settings']

# every setting in Settings
SETTINGS = [
    'after_title', 'apprise_url', 'audio_langs', 'auto_burn',
    'booktype_dvdrom', 'burn_speed', 'disc_type', 'drive',
    'dual_layer_slow', 'eject', 'encoder', 'hw_accel',
    'keep_images_days', 'max_audio', 'max_subtitles', 'on_insert',
    'priority', 'scene_every', 'standard', 'subtitle_langs',
    'subtitles_on', 'tag_after_burn', 'template_home', 'template_movie',
    'template_tv', 'verify', 'watch_collection', 'watch_enabled',
]

# every API the page and automation use
ROUTES = [
    'DELETE /api/isos/{name}', 'DELETE /api/jobs/{job_id}',
    'DELETE /api/menu/templates/{name}', 'DELETE /api/servers/{server_id}',
    'GET /api/backgrounds/{name}', 'GET /api/drives',
    'GET /api/hardware', 'GET /api/health',
    'GET /api/img', 'GET /api/isos',
    'GET /api/jobs', 'GET /api/jobs/{job_id}/log',
    'GET /api/logs', 'GET /api/logs/download',
    'GET /api/menu/fonts', 'GET /api/menu/templates',
    'GET /api/servers', 'GET /api/servers/{server_id}/items/{item_id}',
    'GET /api/servers/{server_id}/items/{item_id}/artwork', 'GET /api/servers/{server_id}/items/{item_id}/children',
    'GET /api/servers/{server_id}/libraries', 'GET /api/servers/{server_id}/libraries/{library_id}/items',
    'GET /api/servers/{server_id}/ping', 'GET /api/servers/{server_id}/search',
    'GET /api/settings', 'GET /api/stats',
    'GET /api/storage', 'POST /api/backgrounds/link',
    'POST /api/backgrounds/upload', 'POST /api/build',
    'POST /api/burn', 'POST /api/design/content',
    'POST /api/isos/{name}/check', 'POST /api/jobs',
    'POST /api/jobs/clear', 'POST /api/jobs/{job_id}/burn',
    'POST /api/make', 'POST /api/menu/pages',
    'POST /api/menu/preview', 'POST /api/menu/templates',
    'POST /api/music/upload', 'POST /api/notify/test',
    'POST /api/plan', 'POST /api/plan/item',
    'POST /api/servers', 'POST /api/storage/clean',
    'POST /api/tracks', 'PUT /api/settings',
]


def test_every_control_is_still_on_the_page():
    missing = [i for i in CONTROLS if f'id="{i}"' not in UI]
    assert not missing, f"controls gone from the page (needs the owner's approval): {missing}"


def test_every_page_and_setting_is_still_there():
    assert not [v for v in PAGES if f'data-view="{v}"' not in UI]
    assert not [o for o in SETTINGS if f'data-set="{o}"' not in UI and f'data-setpill="{o}"' not in UI]


def test_every_api_is_still_there():
    from dvdmaker import api

    have = {f"{m} {r.path}" for r in api.app.routes if hasattr(r, "methods") for m in r.methods}
    missing = [r for r in ROUTES if r not in have]
    assert not missing, f"API routes gone (needs the owner's approval): {missing}"


def test_boxes_that_start_hidden_are_shown_with_the_hidden_attribute():
    """[hidden] wins over display styles, so a box that starts hidden must be shown by clearing
    .hidden, not with style.display. That mix-up hid the Season box for TV shows."""
    starts_hidden = re.findall(r'id="([\w-]+)"[^>]*\shidden[\s>]', UI)
    wrong = [i for i in starts_hidden
             if re.search(r"\$\('%s'\)\.style\.display" % re.escape(i), UI) and f"$('{i}').hidden" not in UI]
    assert not wrong, f"shown with style.display but starts hidden, so it never appears: {wrong}"
