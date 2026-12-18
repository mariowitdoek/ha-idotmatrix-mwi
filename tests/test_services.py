"""Tests of the actions."""

import asyncio
import base64
import datetime
import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from idotmatrix.modules.alarm import Weekday
from idotmatrix.modules.clock import ClockStyle
from idotmatrix.modules.effect import EffectStyle
from idotmatrix.modules.text import TextColorMode, TextMode
from idotmatrix.util.image_utils import ResizeMode
from idotmatrix.util.overlay import TextOverlay
from PIL import Image
import pytest
import voluptuous as vol
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.idotmatrix.const import DOMAIN
from custom_components.idotmatrix.media import async_list_pictures
from homeassistant.components.media_player import MediaClass
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import LIGHT


async def _call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call(DOMAIN, service, {ATTR_ENTITY_ID: LIGHT, **data}, blocking=True)


async def test_show_text(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "show_text", text="Hi", mode="blinking", color_mode="rgb", color=[1, 2, 3], speed=50)

    client.text.show_text.assert_awaited_once_with(
        "Hi",
        font_size=16,
        text_mode=TextMode.BLINKING,
        speed=50,
        text_color_mode=TextColorMode.RGB,
        text_color=(1, 2, 3),
        text_bg_color=None,
    )


async def test_show_clock(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "show_clock", style="hourglass", hour24=False)

    client.clock.show.assert_awaited_once_with(
        ClockStyle.Hourglass, show_date=True, hour24=False, color=(255, 255, 255)
    )
    assert hass.states.get(LIGHT).attributes["effect"] == "Clock"


async def test_set_effect(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "set_effect", style="vertical_rainbow", colors=[[255, 0, 0], [0, 0, 255]])

    client.effect.show.assert_awaited_once_with(EffectStyle.VERTICAL_RAINBOW, [(255, 0, 0), (0, 0, 255)])


async def test_set_effect_needs_two_colors(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    with pytest.raises(vol.Invalid):
        await _call(hass, "set_effect", style="vertical_rainbow", colors=[[255, 0, 0]])


async def test_countdown(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "countdown", action="start", minutes=2, seconds=30)
    client.countdown.start.assert_awaited_once_with(2, 30)

    await _call(hass, "countdown", action="pause")
    client.countdown.pause.assert_awaited_once()

    await _call(hass, "countdown", action="stop")
    client.countdown.stop.assert_awaited_once()


async def test_chronograph(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "chronograph", action="start")
    client.chronograph.start_from_zero.assert_awaited_once()

    await _call(hass, "chronograph", action="resume")
    client.chronograph.resume.assert_awaited_once()


async def test_scoreboard(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "scoreboard", score_1=3, score_2=999)

    client.scoreboard.show.assert_awaited_once_with(3, 999)


async def test_set_pixels(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "set_pixels", color=[255, 0, 0], pixels=[[0, 0], [1, 2]])

    client.graffiti.set_pixels.assert_awaited_once_with((255, 0, 0), [(0, 0), (1, 2)])


async def test_set_eco(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "set_eco", start_time="22:30:00", end_time="06:15:00", brightness=20)

    client.eco.set_mode.assert_awaited_once_with(
        enabled=True, start_hour=22, start_minute=30, end_hour=6, end_minute=15, eco_brightness=20
    )


async def test_music_sync(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "music_sync", scene=4, sensitivity=70)

    client.music_sync.set_mic_type.assert_awaited_once_with(4, sensitivity=70)


async def test_show_image_from_a_file(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "show_image", path=str(image), resize_mode="fill", palletize=True)

    client.image.show_image_file.assert_awaited_once_with(
        str(image), resize_mode=ResizeMode.FILL, palletize=True, background_color=(0, 0, 0), overlay=None
    )


async def test_show_image_passes_png_only_when_set(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "show_image", path=str(image), png=False)

    client.image.show_image_file.assert_awaited_once_with(
        str(image), resize_mode=ResizeMode.FIT, palletize=False, background_color=(0, 0, 0), overlay=None, png=False
    )


async def test_show_image_with_a_text_on_top(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(
        hass, "show_image", path=str(image), overlay_text="64c", overlay_position="top-right",
        overlay_color=(255, 0, 0), overlay_font_size=10, overlay_background=False,
    )

    overlay = client.image.show_image_file.await_args.kwargs["overlay"]
    assert overlay == TextOverlay("64c", position="top-right", color=(255, 0, 0), font_size=10, background=None)


async def test_text_on_top_keeps_the_defaults_of_the_library(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "show_image", path=str(image), overlay_text="Hi", overlay_position="center")

    assert client.image.show_image_file.await_args.kwargs["overlay"] == TextOverlay("Hi", position="center")


async def test_show_gif_with_a_text_on_top(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    with patch("custom_components.idotmatrix.services.async_fetch", AsyncMock(return_value=("/tmp/a.gif", False))):
        await _call(hass, "show_gif", url="https://example.com/a.gif", overlay_text="Hi")

    assert client.gif.upload_gif_file.await_args.kwargs["overlay"] == TextOverlay("Hi")


async def test_stored_slideshow_with_a_text_on_top(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    (tmp_path / "a.png").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path), store=True, overlay_text="Album")

    assert client.materials.store.await_args.kwargs["overlay"] == TextOverlay("Album")


async def test_uploads_wait_for_the_pause_after_the_last_one(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    starts: list[float] = []

    async def _record(*args, **kwargs) -> None:
        starts.append(hass.loop.time())

    client.image.show_image_file.side_effect = _record

    with patch("custom_components.idotmatrix.device.UPLOAD_PAUSE", 0.2):
        await asyncio.gather(*(_call(hass, "show_image", path=str(image)) for _ in range(3)))

    assert len(starts) == 3
    assert starts[1] - starts[0] >= 0.19
    assert starts[2] - starts[1] >= 0.19


async def test_other_commands_do_not_wait_for_the_pause(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    with patch("custom_components.idotmatrix.device.UPLOAD_PAUSE", 30):
        await _call(hass, "show_image", path=str(image))
        await asyncio.wait_for(_call(hass, "show_text", text="Hi"), timeout=2)

    client.text.show_text.assert_awaited_once()


def _encoded(fmt: str, frames: int = 1) -> tuple[bytes, str]:
    """An image file drawn in memory, and its content as base64."""
    images = [Image.new("RGB", (8, 8), (index * 40, 0, 0)) for index in range(frames)]
    buffer = io.BytesIO()
    images[0].save(buffer, format=fmt, save_all=frames > 1, append_images=images[1:])
    content = buffer.getvalue()
    return content, base64.b64encode(content).decode()


async def _capture_upload(mock: AsyncMock) -> dict:
    seen = {}

    async def upload(path, **kwargs):
        seen["content"] = Path(path).read_bytes()
        seen["path"] = path

    mock.side_effect = upload
    return seen


async def test_show_image_from_data(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    content, encoded = _encoded("PNG")
    seen = await _capture_upload(client.image.show_image_file)

    await _call(hass, "show_image", data=encoded)

    assert seen["content"] == content
    assert not Path(seen["path"]).exists()  # the temporary file is removed


async def test_show_gif_from_data(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    content, encoded = _encoded("GIF", frames=3)
    seen = await _capture_upload(client.gif.upload_gif_file)

    await _call(hass, "show_gif", data=encoded, duration_per_frame=50)

    assert seen["content"] == content
    assert client.gif.upload_gif_file.await_args.kwargs["duration_per_frame_in_ms"] == 50
    assert not Path(seen["path"]).exists()


async def test_frame_duration_starts_at_20_ms(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    _, encoded = _encoded("GIF", frames=3)

    # a GIF stores delays in steps of 10 ms, and 10 ms is played as 100 ms, so the library refuses less than 20 ms
    with pytest.raises(vol.Invalid):
        await _call(hass, "show_gif", data=encoded, duration_per_frame=19)

    client.gif.upload_gif_file.assert_not_awaited()


async def test_data_has_to_be_base64(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    with pytest.raises(vol.Invalid, match="base64"):
        await _call(hass, "show_image", data="no base64!")

    client.image.show_image_file.assert_not_awaited()


async def test_data_has_to_be_an_image(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    with pytest.raises(HomeAssistantError, match="no image file"):
        await _call(hass, "show_gif", data=base64.b64encode(b"GIF89a but nothing else").decode())

    client.gif.upload_gif_file.assert_not_awaited()


async def test_data_is_limited_in_size(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    with (
        patch("custom_components.idotmatrix.services.MAX_DOWNLOAD_BYTES", 10),
        pytest.raises(vol.Invalid, match="larger"),
    ):
        await _call(hass, "show_image", data=_encoded("PNG")[1])

    client.image.show_image_file.assert_not_awaited()


async def test_data_is_one_source_of_many(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    with pytest.raises(vol.Invalid):
        await _call(hass, "show_image", data=_encoded("PNG")[1], url="https://example.com/a.png")


async def test_show_image_needs_a_source(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    with pytest.raises(vol.Invalid):
        await _call(hass, "show_image")


async def test_show_image_not_in_an_allowed_folder(hass: HomeAssistant, setup: MockConfigEntry, tmp_path: Path) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")

    with pytest.raises(HomeAssistantError, match="not allowed"):
        await _call(hass, "show_image", path=str(image))


async def test_show_image_file_not_found(hass: HomeAssistant, setup: MockConfigEntry, tmp_path: Path) -> None:
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    with pytest.raises(HomeAssistantError, match="does not exist"):
        await _call(hass, "show_image", path=str(tmp_path / "missing.png"))


async def test_show_gif_from_an_url(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    seen = {}

    async def upload(path, **kwargs):
        seen["content"] = Path(path).read_bytes()
        seen["path"] = path
        seen["kwargs"] = kwargs

    client.gif.upload_gif_file.side_effect = upload
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.content.iter_chunked = _chunks(b"GIF89a")
    response.content_type = "image/gif"
    session = MagicMock()
    session.get.return_value.__aenter__ = AsyncMock(return_value=response)
    session.get.return_value.__aexit__ = AsyncMock(return_value=False)

    with patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session):
        await _call(hass, "show_gif", url="https://example.com/a.gif", duration_per_frame=100)

    assert seen["content"] == b"GIF89a"
    assert seen["kwargs"]["duration_per_frame_in_ms"] == 100
    assert not Path(seen["path"]).exists()  # the temporary file is removed


async def test_download_failure(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    session = MagicMock()
    session.get.side_effect = OSError("no network")

    with patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session):
        with pytest.raises(HomeAssistantError, match="Could not download"):
            await _call(hass, "show_image", url="https://example.com/a.png")


async def test_invalid_values_from_the_library_are_reported(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock
) -> None:
    client.text.show_text.side_effect = ValueError("bad color")

    with pytest.raises(HomeAssistantError, match="bad color"):
        await _call(hass, "show_text", text="x")


def _chunks(content: bytes):
    """A body that arrives in pieces of 3 bytes."""

    def iter_chunked(_size: int):
        async def pieces():
            for start in range(0, len(content), 3):
                yield content[start : start + 3]

        return pieces()

    return iter_chunked


def _session(content: bytes = b"png", content_type: str = "image/png") -> MagicMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.content.iter_chunked = _chunks(content)
    response.content_type = content_type
    session = MagicMock()
    session.get.return_value.__aenter__ = AsyncMock(return_value=response)
    session.get.return_value.__aexit__ = AsyncMock(return_value=False)
    return session


async def test_show_image_from_a_path_of_home_assistant(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock
) -> None:
    """The cover of a media player is served by Home Assistant itself, so the address is relative."""
    session = _session()

    with (
        patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session),
        patch("custom_components.idotmatrix.media.get_url", return_value="http://ha.local:8123"),
        patch("custom_components.idotmatrix.media.async_sign_path", side_effect=lambda hass, path, *a, **kw: path + "&authSig=1"),
    ):
        await _call(hass, "show_image", url="/api/media_player_proxy/media_player.x?token=abc")

    session.get.assert_called_once_with("http://ha.local:8123/api/media_player_proxy/media_player.x?token=abc&authSig=1")
    client.image.show_image_file.assert_awaited_once()


async def test_show_image_from_a_media_source(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    session = _session()
    play_media = MagicMock(url="/media/local/a.png")

    with (
        patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session),
        patch(
            "custom_components.idotmatrix.media.media_source.async_resolve_media", AsyncMock(return_value=play_media)
        ) as resolve,
        patch("custom_components.idotmatrix.media.get_url", return_value="http://ha.local:8123"),
        patch("custom_components.idotmatrix.media.async_sign_path", side_effect=lambda hass, path, *a, **kw: path + "?authSig=1"),
    ):
        await _call(hass, "show_image", media_content_id="media-source://media_source/local/a.png")

    resolve.assert_awaited_once_with(hass, "media-source://media_source/local/a.png", None)
    session.get.assert_called_once_with("http://ha.local:8123/media/local/a.png?authSig=1")
    client.image.show_image_file.assert_awaited_once()


@pytest.fixture
def fast_slideshow():
    """The pause between two pictures of a slideshow is only a switch of the event loop."""
    real_sleep = asyncio.sleep

    async def sleep(_delay: float) -> None:
        await real_sleep(0.01)

    with patch("custom_components.idotmatrix.services.asyncio.sleep", sleep):
        yield


async def _wait_for(condition) -> None:
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


def _shown(client: MagicMock) -> list[str]:
    return [Path(call.args[0]).name for call in client.image.show_image_file.await_args_list]


async def test_slideshow_cycles_through_a_folder(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    for name in ("b.jpg", "a.png", "notes.txt"):
        (tmp_path / name).write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path), interval=10)
    await _wait_for(lambda: len(client.image.show_image_file.await_args_list) >= 3)
    await _call(hass, "stop_slideshow")

    assert _shown(client)[:3] == ["a.png", "b.jpg", "a.png"]
    shown = len(client.image.show_image_file.await_args_list)
    await asyncio.sleep(0.05)
    assert len(client.image.show_image_file.await_args_list) == shown


async def test_slideshow_shows_animated_gifs_as_gifs(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    (tmp_path / "a.gif").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path))
    await _wait_for(lambda: client.gif.upload_gif_file.await_count >= 1)
    await _call(hass, "stop_slideshow")

    client.image.show_image_file.assert_not_awaited()


async def test_slideshow_ignores_subfolders_unless_recursive(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.png").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path))
    await _wait_for(lambda: len(_shown(client)) >= 3)
    await _call(hass, "stop_slideshow")

    assert set(_shown(client)) == {"a.png"}


async def test_recursive_slideshow_includes_subfolders(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "sub" / "deeper").mkdir(parents=True)
    (tmp_path / "sub" / "b.png").write_bytes(b"x")
    (tmp_path / "sub" / "deeper" / "c.jpg").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path), recursive=True)
    await _wait_for(lambda: len(_shown(client)) >= 3)
    await _call(hass, "stop_slideshow")

    assert _shown(client)[:3] == ["a.png", "b.png", "c.jpg"]


async def test_recursive_listing_of_a_media_source_folder(hass: HomeAssistant) -> None:
    def item(content_id: str, *, folder: bool) -> MagicMock:
        return MagicMock(
            media_content_id=content_id,
            media_class=MediaClass.DIRECTORY if folder else MediaClass.IMAGE,
            can_play=not folder,
            can_expand=folder,
        )

    tree = {
        "media-source://media_source/dpf/.": [item("media-source://media_source/dpf/a.png", folder=False),
                                              item("media-source://media_source/dpf/sub", folder=True)],
        "media-source://media_source/dpf/sub": [item("media-source://media_source/dpf/sub/b.png", folder=False)],
    }

    async def browse(_hass: HomeAssistant, content_id: str) -> MagicMock:
        return MagicMock(children=tree[content_id])

    with patch("custom_components.idotmatrix.media.media_source.async_browse_media", browse):
        flat = await async_list_pictures(hass, None, "media-source://media_source/dpf/.")
        deep = await async_list_pictures(hass, None, "media-source://media_source/dpf/.", recursive=True)

    assert [p["media_content_id"] for p in flat] == ["media-source://media_source/dpf/a.png"]
    assert [p["media_content_id"] for p in deep] == [
        "media-source://media_source/dpf/a.png",
        "media-source://media_source/dpf/sub/b.png",
    ]


async def test_stored_slideshow_puts_the_pictures_into_the_slots(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    for name in ("b.jpg", "a.png", "c.png"):
        (tmp_path / name).write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path), store=True, slots=[7, 4, 5], interval=20)

    client.materials.store.assert_awaited_once()
    args, kwargs = client.materials.store.await_args
    assert [Path(path).name for path in args[0]] == ["a.png", "b.jpg", "c.png"]
    assert kwargs["slots"] == [4, 5, 7]
    assert kwargs["display_time"] == 20
    # the display cycles by itself, nothing runs in Home Assistant
    assert hass.states.get(LIGHT) is not None
    client.image.show_image_file.assert_not_awaited()


async def test_stored_slideshow_uses_all_slots_by_default_and_only_as_many_as_there_are(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    for number in range(15):
        (tmp_path / f"{number:02}.png").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path), store=True)

    args, kwargs = client.materials.store.await_args
    assert kwargs["slots"] == list(range(12))
    assert [Path(path).name for path in args[0]] == [f"{number:02}.png" for number in range(12)]


async def test_stored_slideshow_ends_a_running_slideshow(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    (tmp_path / "a.png").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    await _call(hass, "start_slideshow", folder=str(tmp_path))
    await _wait_for(lambda: len(_shown(client)) >= 1)

    await _call(hass, "start_slideshow", folder=str(tmp_path), store=True)

    shown = len(client.image.show_image_file.await_args_list)
    await asyncio.sleep(0.05)
    assert len(client.image.show_image_file.await_args_list) == shown
    client.materials.store.assert_awaited_once()


@pytest.mark.parametrize("slots", [[12], [-1], [1, 1], []])
async def test_stored_slideshow_rejects_invalid_slots(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, slots: list[int]
) -> None:
    (tmp_path / "a.png").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    with pytest.raises(vol.Invalid):
        await _call(hass, "start_slideshow", folder=str(tmp_path), store=True, slots=slots)

    client.materials.store.assert_not_awaited()


async def test_slideshow_picks_up_new_pictures(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    (tmp_path / "a.png").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "start_slideshow", folder=str(tmp_path))
    await _wait_for(lambda: len(_shown(client)) >= 1)
    (tmp_path / "b.png").write_bytes(b"x")
    await _wait_for(lambda: "b.png" in _shown(client))
    await _call(hass, "stop_slideshow")


async def test_slideshow_goes_on_after_a_broken_picture(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    for name in ("a.png", "b.png"):
        (tmp_path / name).write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    client.image.show_image_file.side_effect = [ValueError("broken"), None, None]

    await _call(hass, "start_slideshow", folder=str(tmp_path))
    await _wait_for(lambda: len(client.image.show_image_file.await_args_list) >= 3)
    await _call(hass, "stop_slideshow")


async def test_showing_something_else_ends_the_slideshow(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path, fast_slideshow: None
) -> None:
    (tmp_path / "a.png").write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    await _call(hass, "start_slideshow", folder=str(tmp_path))
    await _wait_for(lambda: len(_shown(client)) >= 1)

    await _call(hass, "show_text", text="Hi")

    shown = len(_shown(client))
    await asyncio.sleep(0.1)
    assert len(_shown(client)) == shown


async def test_slideshow_needs_pictures(hass: HomeAssistant, setup: MockConfigEntry, tmp_path: Path) -> None:
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    with pytest.raises(vol.Invalid, match="no pictures"):
        await _call(hass, "start_slideshow", folder=str(tmp_path))


async def test_slideshow_needs_a_folder(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    with pytest.raises(vol.Invalid, match="folder or media_content_id"):
        await _call(hass, "start_slideshow")


async def test_fields_left_empty_in_the_ui_are_ignored(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, tmp_path: Path
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"x")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await _call(hass, "show_image", path=str(image), url=None, media_content_id=None)
    await _call(hass, "show_image", path=str(image), url="", media_content_id="")

    assert client.image.show_image_file.await_count == 2


async def test_media_picker_value_is_accepted(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    session = _session()
    play_media = MagicMock(url="/media/local/a.png")

    with (
        patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session),
        patch("custom_components.idotmatrix.media.media_source.async_resolve_media", AsyncMock(return_value=play_media)),
        patch("custom_components.idotmatrix.media.get_url", return_value="http://x"),
        patch("custom_components.idotmatrix.media.async_sign_path", side_effect=lambda hass, path, *a, **kw: path),
    ):
        await _call(
            hass,
            "show_image",
            media_content_id={
                "media_content_id": "media-source://media_source/local/a.png",
                "media_content_type": "image/png",
            },
        )

    session.get.assert_called_once_with("http://x/media/local/a.png")


async def test_download_that_is_not_a_picture(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    session = _session(b"<html>login</html>", content_type="text/html")

    with patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session):
        with pytest.raises(HomeAssistantError, match="not a picture, but text/html"):
            await _call(hass, "show_image", url="https://example.com/a.png")

    client.image.show_image_file.assert_not_awaited()


async def test_broken_picture_is_reported(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    client.image.show_image_file.side_effect = OSError("image file is truncated")
    session = _session()

    with patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session):
        with pytest.raises(HomeAssistantError, match="truncated"):
            await _call(hass, "show_image", url="https://example.com/a.png")

async def test_image_entity_url_is_signed(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    """/api/image_proxy answers 403 without a token or signature."""
    session = _session()

    with (
        patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session),
        patch("custom_components.idotmatrix.media.get_url", return_value="http://ha.local:8123"),
    ):
        await _call(hass, "show_image", url="/api/image_proxy/image.cover")

    url = session.get.call_args.args[0]
    assert url.startswith("http://ha.local:8123/api/image_proxy/image.cover?authSig=")


async def test_image_entity_url_is_signed(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    """/api/image_proxy answers 403 without a token or signature."""
    session = _session()

    with (
        patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session),
        patch("custom_components.idotmatrix.media.get_url", return_value="http://ha.local:8123"),
    ):
        await _call(hass, "show_image", url="/api/image_proxy/image.cover")

    url = session.get.call_args.args[0]
    assert url.startswith("http://ha.local:8123/api/image_proxy/image.cover?authSig=")


@pytest.mark.parametrize(
    ("resolved", "fetched"),
    [
        ("/api/image_proxy_stream/image.cover", "/api/image_proxy/image.cover"),
        ("/api/camera_proxy_stream/camera.door?token=1", "/api/camera_proxy/camera.door?token=1"),
    ],
)
async def test_stream_of_a_media_source_becomes_the_current_picture(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, resolved: str, fetched: str
) -> None:
    session = _session()

    with (
        patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session),
        patch(
            "custom_components.idotmatrix.media.media_source.async_resolve_media",
            AsyncMock(return_value=MagicMock(url=resolved)),
        ),
        patch("custom_components.idotmatrix.media.get_url", return_value="http://x"),
        patch("custom_components.idotmatrix.media.async_sign_path", side_effect=lambda hass, path, *a, **kw: path),
    ):
        await _call(hass, "show_image", media_content_id="media-source://image/image.cover")

    session.get.assert_called_once_with(f"http://x{fetched}")


async def test_picture_that_arrives_in_pieces_is_complete(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock
) -> None:
    seen = {}

    async def show(path, **kwargs):
        seen["content"] = Path(path).read_bytes()

    client.image.show_image_file.side_effect = show
    session = _session(b"0123456789")

    with patch("custom_components.idotmatrix.media.async_get_clientsession", return_value=session):
        await _call(hass, "show_image", url="https://example.com/a.png")

    assert seen["content"] == b"0123456789"


async def test_set_alarm(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    client.common.get_device_info.reset_mock()
    with patch("custom_components.idotmatrix.services.async_fetch", AsyncMock(return_value=("/tmp/a.gif", False))):
        await _call(
            hass, "set_alarm", url="https://example.com/a.gif", time="07:30:00", weekdays=["mon", "fri"],
            ring_duration=30, buzzer=False,
        )

    # the time of Home Assistant is set first, not the one of the system the library would take
    client.common.get_device_info.assert_awaited_once()
    client.alarm.set_alarm.assert_awaited_once_with(
        file_path="/tmp/a.gif",
        sync_time=False,
        resize_mode=ResizeMode.FIT,
        background_color=(0, 0, 0),
        slot=0,
        hour=7,
        minute=30,
        weekdays=[Weekday.MONDAY, Weekday.FRIDAY],
        ring_duration=30,
        buzzer=False,
    )


async def test_set_alarm_defaults(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    with patch("custom_components.idotmatrix.services.async_fetch", AsyncMock(return_value=("/tmp/a.png", False))):
        await _call(hass, "set_alarm", url="https://example.com/a.png", time="21:18:00")

    kwargs = client.alarm.set_alarm.await_args.kwargs
    assert (kwargs["slot"], kwargs["weekdays"], kwargs["ring_duration"], kwargs["buzzer"]) == (0, [], 10, True)


async def test_set_alarm_needs_a_picture_and_a_time(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    with pytest.raises(vol.Invalid):
        await _call(hass, "set_alarm", time="07:30:00")
    with pytest.raises(vol.Invalid):
        await _call(hass, "set_alarm", url="https://example.com/a.gif")
    with pytest.raises(vol.Invalid):
        await _call(hass, "set_alarm", url="https://example.com/a.gif", time="07:30:00", slot=10)

    client.alarm.set_alarm.assert_not_awaited()


async def test_disable_alarm(hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock) -> None:
    await _call(hass, "disable_alarm", slot=2, time="06:05:00", weekdays=["sun"], ring_duration=900)

    client.alarm.disable_alarm.assert_awaited_once_with(
        slot=2, hour=6, minute=5, weekdays=[Weekday.SUNDAY], ring_duration=900, buzzer=True
    )
