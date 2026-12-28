"""Videos filmed in the Mini App go to editing: the receiver, its address and the admin's switch.

app_upload.py takes the file, tunnel.py gives it an internet address, bot.py queues the video. This
module holds them together: it tells the Mini App button where videos can go (`info_for`) and has
the admin command /camera, where the owner accepts Cloudflare's terms and switches it on. Until
then people can film in the app and save the video themselves; everything else works as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app_upload import AppUploads, AppUploadSettings, clean_video, serve
from tunnel import LICENSE_URL, PRIVACY_URL, TERMS_URL, Tunnel

logger = logging.getLogger(__name__)

PREFIX = "cam:"
START_WAIT = 150.0  # the first start downloads the program (about 60 MB)

OFFER = (
    "📹 <b>Ilovadan videoni montajga qabul qilish</b>\n\n"
    "Odamlar ilovada suflyor bilan video olib, «Montajga yuborish»ni bosadi. Video internet orqali "
    "to'g'ri shu kompyuterga keladi, boshqa joyda saqlanmaydi. Ssenariy, sozlama va montaj holati ham "
    "shu ulanish bilan ilovaning o'zida ishlaydi.\n\n"
    "Buning uchun kompyuterga Cloudflare'ning bepul <b>cloudflared</b> dasturi yuklanadi (60 MB atrofida) "
    "va shu botga olib keladigan vaqtinchalik https manzil ochadi. Hisob, karta va domen kerak emas. "
    "Cloudflare bu xizmatni sinov uchun deb aytadi va uzluksiz ishlashiga kafolat bermaydi.\n\n"
    "«Roziman, yoqish»ni bossangiz, Cloudflare litsenziyasi, shartlari va maxfiylik siyosatini "
    "o'z nomingizdan qabul qilasiz. Istalgan payt /camera orqali o'chirasiz."
)
HINT = "📹 Ilovada suflyor bilan video olish tayyor. Videolar botga kelishi uchun uni bir marta yoqasiz: /camera"


def offer_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Litsenziya", url=LICENSE_URL), InlineKeyboardButton(text="Shartlar", url=TERMS_URL),
         InlineKeyboardButton(text="Maxfiylik", url=PRIVACY_URL)],
        [InlineKeyboardButton(text="✅ Roziman, yoqish", callback_data=PREFIX + "on")],
    ])


def state_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔄 Holat", callback_data=PREFIX + "state"),
        InlineKeyboardButton(text="O'chirish", callback_data=PREFIX + "off"),
    ]])


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower() if parts.netloc else ""


class AppCamera:
    def __init__(self, cfg: Any, *, data_dir: Path, on_video: Callable[[int, Path, float], Awaitable[dict]],
                 tunnel: Callable[..., Tunnel] = Tunnel) -> None:
        self.settings: AppUploadSettings = cfg.app_upload
        self.max_seconds = int(cfg.max_duration_sec)
        self._folder = data_dir / "cloudflared"
        self._make_tunnel = tunnel

        async def clean(src: Path, dst: Path) -> float:
            return await clean_video(src, dst, ffmpeg=cfg.ffmpeg_bin, ffprobe=cfg.ffprobe_bin,
                                     max_seconds=cfg.duration_limit_with_grace)

        # Only our own pages may send from a browser.
        pages = {origin_of(cfg.miniapp.url), origin_of(cfg.teleprompter.url)} - {""}
        self.uploads = AppUploads(secret=cfg.bot_token, tmp_dir=cfg.tmp_dir, max_mb=self.settings.max_mb,
                                  on_video=on_video, clean=clean, origins=pages)
        self.tunnel: Tunnel | None = None
        self.on_address: Callable[[str], Awaitable[None]] | None = None  # bot.py: the menu button
        self._told: asyncio.Task | None = None
        self._runner: Any = None
        self.error = ""

    def live(self, api: Any) -> None:
        """app_api.LiveApi answers /app/... from now on."""
        self.uploads.api, self.uploads.video = api.handle, api.video

    def _tell(self, address: str) -> None:
        if self.on_address is None:
            return
        if self._told is not None:
            self._told.cancel()  # only the newest address counts
        self._told = asyncio.ensure_future(self.on_address(address))
        self._told.add_done_callback(lambda task: task.cancelled() or (
            task.exception() and logger.warning("The menu button was not updated: %s", task.exception())))

    async def start(self) -> None:
        """Opens the receiver, and the tunnel when the owner has switched it on. Never raises."""
        if not self.settings.enabled:
            return
        try:
            await asyncio.to_thread(self.uploads.clear_leftovers)
            wanted, tunnel = self.settings.port, None
            if not self.settings.url:
                tunnel = self._make_tunnel(self._folder, port=0, instance=self.uploads.instance)
                wanted = await asyncio.to_thread(tunnel.last_port)
            try:
                self._runner, port = await serve(self.uploads, wanted)
            except OSError:
                if self.settings.url or not wanted:
                    raise
                self._runner, port = await serve(self.uploads, 0)  # taken meanwhile: a new address then
        except Exception as exc:  # noqa: BLE001 - the bot works without it
            self.error = f"{type(exc).__name__}: {exc}"[:200]
            logger.warning("The receiver for app videos did not start: %s", self.error)
            return
        if tunnel is not None:
            self.tunnel, tunnel.port = tunnel, port
            self.tunnel.on_url = self._tell
            if not self.tunnel.accepted:
                self._tell("")  # a button from before it was switched off would lead nowhere
            self.tunnel.start()
        else:
            self._tell(self.settings.url)

    async def stop(self, *, restart: bool = False) -> None:
        """`restart`: the bot comes back at once, so the tunnel stays open and keeps its address."""
        if self._told is not None:
            self._told.cancel()
        with contextlib.suppress(Exception):
            if self.tunnel is not None:
                await self.tunnel.stop(keep=restart)
        with contextlib.suppress(Exception):
            if self._runner is not None:
                await self._runner.cleanup()

    @property
    def address(self) -> str:
        if self._runner is None:
            return ""
        return self.settings.url or (self.tunnel.url if self.tunnel is not None else "")

    @property
    def app_address(self) -> str | None:
        """For the app's buttons: None while the live side is off, "" while its address is not known yet."""
        if self._runner is None or (self.tunnel is not None and not self.tunnel.accepted):
            return None
        return self.address

    def info_for(self, user_id: int) -> dict | None:
        """What the page needs to send this user's video, or None while nothing can come in."""
        address = self.address
        if not address:
            return None
        return {"u": address, "k": self.uploads.make_pass(user_id), "s": self.max_seconds,
                "m": self.settings.max_mb}

    def hint(self) -> str | None:
        """Told to the admins once, after the update that brought this."""
        if self.tunnel is None or self.tunnel.accepted:
            return None
        told = self._folder / "told"
        if told.exists() or (self._folder / "accepted.json").exists():
            return None
        with contextlib.suppress(OSError):
            self._folder.mkdir(parents=True, exist_ok=True)
            told.touch()
        return HINT

    def status_text(self) -> str:
        if not self.settings.enabled:
            return "📹 Ilovadan video qabul qilish .env da o'chirilgan (APP_UPLOAD=0)."
        if self._runner is None:
            return f"⚠️ Video qabul qilgich ishga tushmadi: {html.escape(self.error or '?')}"
        if self.settings.url:
            return "✅ Ilovadagi videolar o'z manzilingiz (APP_UPLOAD_URL) orqali keladi."
        assert self.tunnel is not None
        state, error = self.tunnel.state, html.escape(self.tunnel.error)
        return {
            "on": "✅ Yoqilgan: ilovadagi videolar shu kompyuterga keladi. Ilova /start ostidagi tugmadan ochiladi.",
            "loading": "⏳ cloudflared dasturi yuklanyapti…",
            "starting": "⏳ Manzil ochilyapti, bir daqiqacha…",
            "failed": f"⚠️ Hozir ulanmadi, bot o'zi qayta urinadi.\n<code>{error}</code>",
        }.get(state, "📹 O'chiq.")


def create_camera_router(*, camera: AppCamera, admin_ids: set[int]) -> Router:
    router = Router()

    def _admin(event: Any) -> bool:
        return event.from_user is not None and event.from_user.id in admin_ids

    def _screen() -> tuple[str, InlineKeyboardMarkup | None]:
        if camera.tunnel is None:
            return camera.status_text(), None
        if not camera.tunnel.accepted:
            return OFFER, offer_keyboard()
        return camera.status_text(), state_keyboard()

    @router.message(Command("camera", "kamera"))
    async def cmd_camera(message: Message) -> None:
        if not _admin(message) or message.chat.type != "private":
            return  # like the other admin commands: no answer for anyone else
        text, markup = _screen()
        await message.answer(text, parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True)

    async def _show(callback: CallbackQuery) -> None:
        text, markup = _screen()
        with contextlib.suppress(Exception):  # "message is not modified"
            await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup,  # type: ignore[union-attr]
                                             disable_web_page_preview=True)

    @router.callback_query(F.data.startswith(PREFIX))
    async def handle_camera(callback: CallbackQuery) -> None:
        if not _admin(callback) or camera.tunnel is None:
            await callback.answer()
            return
        action, tunnel = (callback.data or "")[len(PREFIX):], camera.tunnel
        await callback.answer()
        if action == "off":
            await tunnel.turn_off(callback.from_user.id)
        elif action == "on" and not tunnel.accepted:
            logger.info("Admin %s accepted Cloudflare's terms and switched app videos on.", callback.from_user.id)
            await tunnel.turn_on(callback.from_user.id)
            await _show(callback)
            loop = asyncio.get_running_loop()
            until = loop.time() + START_WAIT
            while tunnel.accepted and tunnel.state not in ("on", "failed") and loop.time() < until:
                tunnel.changed.clear()
                with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
                    await asyncio.wait_for(tunnel.changed.wait(), max(1.0, until - loop.time()))
        await _show(callback)

    return router
