"""XP, level cards, and bot-directory features for the Discord bot."""

from __future__ import annotations

import asyncio
import copy
import json
import math
import os
import random
import re
import time

import discord
from discord import app_commands
from bot_persistence import load_document, save_document_async


LEVEL_DATA_FILE = "level_data.json"
LEVEL_XP_BASE = 100
MESSAGE_XP_COOLDOWN = 60
REACTION_XP_COOLDOWN = 45
PROFILE_UPDATE_COOLDOWN = 30
VOICE_XP_INTERVAL = 60
LEADERBOARD_PAGE_SIZE = 10
BOT_DIRECTORY_MARKER_FIELD = "ชื่อบอท"

LEVELUP_STYLE_DEFAULTS = {
    "title": "🎉 {display_name} เลเวลอัป!",
    "description": "ยินดีด้วย {mention} คุณขึ้นเลเวล {level} แล้ว!",
    "color": "5865F2",
    "image_url": "",
    "footer": "ตอนนี้มี {xp} XP • อันดับ {rank}",
}

PROFILE_STYLE_DEFAULTS = {
    "title": "🏆 เลเวลของ {display_name}",
    "description": "ความคืบหน้าของคุณใน **{server}**",
    "color": "5865F2",
    "image_url": "",
    "footer": "อันดับที่ {rank} • XP ทั้งหมด {xp}",
}

BOT_NAME_FIELD_ALIASES = {
    "bot",
    "bot name",
    "name",
    "ชื่อบอท",
    "ชื่อ",
}


def _read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError) as error:
        print(f"leveling: could not read {path}: {error}")
        return default


def _write_json_atomic(path: str, data) -> None:
    temporary_path = f"{path}.tmp"
    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    os.replace(temporary_path, path)


class XPStyleModal(discord.ui.Modal):
    def __init__(
        self,
        system: "LevelingSystem",
        guild_id: int,
        channel: discord.TextChannel,
        style_key: str,
        existing: dict,
        uploaded_image_url: str = "",
    ):
        modal_title = (
            "ตั้งค่าการ์ดประกาศเลเวล"
            if style_key == "levelup"
            else "ตั้งค่าการ์ด XP รายคน"
        )
        super().__init__(title=modal_title)
        self.system = system
        self.guild_id = guild_id
        self.channel = channel
        self.style_key = style_key
        self.uploaded_image_url = uploaded_image_url

        self.title_input = discord.ui.TextInput(
            label="หัวข้อการ์ด",
            default=str(existing.get("title", ""))[:256],
            max_length=256,
            required=True,
        )
        self.description_input = discord.ui.TextInput(
            label="ข้อความหลัก",
            default=str(existing.get("description", ""))[:4000],
            max_length=4000,
            style=discord.TextStyle.paragraph,
            required=True,
        )
        self.color_input = discord.ui.TextInput(
            label="สี Embed เช่น #5865F2",
            default=f"#{str(existing.get('color', '5865F2')).lstrip('#')}"[:7],
            max_length=7,
            required=True,
        )
        self.image_input = discord.ui.TextInput(
            label="URL รูปใหญ่ (ถ้าไม่ได้อัปโหลดภาพ)",
            default=""
            if uploaded_image_url
            else str(existing.get("image_url", ""))[:500],
            max_length=500,
            required=False,
        )
        self.footer_input = discord.ui.TextInput(
            label="ข้อความท้ายการ์ด",
            default=str(existing.get("footer", ""))[:2048],
            max_length=2048,
            required=False,
        )
        for item in (
            self.title_input,
            self.description_input,
            self.color_input,
            self.image_input,
            self.footer_input,
        ):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not self.system._can_manage(interaction)
        ):
            return await interaction.response.send_message(
                "❌ ต้องมีสิทธิ์จัดการเซิร์ฟเวอร์จึงบันทึกการตั้งค่านี้ได้",
                ephemeral=True,
            )
        if not self.system._channel_ready(self.channel, interaction.guild):
            return await interaction.response.send_message(
                "❌ บอทไม่มีสิทธิ์ส่งการ์ดในห้องที่เลือกแล้ว",
                ephemeral=True,
            )

        color = self.color_input.value.strip().lstrip("#")
        if len(color) not in (3, 6) or not re.fullmatch(
            r"[0-9a-fA-F]+", color
        ):
            return await interaction.response.send_message(
                "❌ สีไม่ถูกต้อง กรุณาใช้รูปแบบ `#5865F2`",
                ephemeral=True,
            )

        image_url = self.uploaded_image_url or self.image_input.value.strip()
        if image_url and not re.match(r"^https?://", image_url, re.IGNORECASE):
            return await interaction.response.send_message(
                "❌ URL รูปภาพต้องขึ้นต้นด้วย `http://` หรือ `https://`",
                ephemeral=True,
            )

        config = self.system.leveling_configs.setdefault(
            str(self.guild_id), {}
        )
        config[f"{self.style_key}_channel_id"] = self.channel.id
        config[f"{self.style_key}_style"] = {
            "title": self.title_input.value.strip(),
            "description": self.description_input.value.strip(),
            "color": color.upper(),
            "image_url": image_url,
            "footer": self.footer_input.value.strip(),
        }
        try:
            self.system._save_config_sections()
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"leveling: failed to save settings: {error}")
            return await interaction.response.send_message(
                "❌ บันทึกการตั้งค่าไม่สำเร็จ กรุณาลองใหม่",
                ephemeral=True,
            )

        if self.style_key == "profile":
            asyncio.create_task(
                self.system.sync_existing_profile_cards(interaction.guild)
            )
            message = (
                f"✅ ตั้งค่าการ์ด XP ใน {self.channel.mention} แล้ว "
                "กำลังสร้าง/ย้ายการ์ดของสมาชิกที่มี XP"
            )
        else:
            message = (
                f"✅ ตั้งค่าประกาศเลเวลอัปใน {self.channel.mention} แล้ว"
            )

        await interaction.response.send_message(
            message
            + "\nตัวแปรที่ใช้ได้: `{mention}` `{username}` "
            "`{display_name}` `{server}` `{level}` `{xp}` "
            "`{next_xp}` `{rank}` `{progress}`",
            ephemeral=True,
        )


class LeaderboardView(discord.ui.View):
    def __init__(
        self,
        system: "LevelingSystem",
        guild_id: int,
        page: int,
        page_count: int,
    ):
        super().__init__(timeout=300)
        self.system = system
        self.guild_id = guild_id
        self.page = page
        self.page_count = page_count

        self.previous_button = discord.ui.Button(
            label="ก่อนหน้า",
            emoji="◀️",
            style=discord.ButtonStyle.secondary,
            disabled=page <= 1,
        )
        self.next_button = discord.ui.Button(
            label="ถัดไป",
            emoji="▶️",
            style=discord.ButtonStyle.secondary,
            disabled=page >= page_count,
        )
        self.refresh_button = discord.ui.Button(
            label="รีเฟรช",
            emoji="🔄",
            style=discord.ButtonStyle.primary,
        )
        self.previous_button.callback = self.previous_page
        self.next_button.callback = self.next_page
        self.refresh_button.callback = self.refresh
        self.add_item(self.previous_button)
        self.add_item(self.refresh_button)
        self.add_item(self.next_button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            await interaction.response.send_message(
                "❌ ปุ่มนี้ใช้ได้เฉพาะในเซิร์ฟเวอร์ที่แสดงอันดับนี้",
                ephemeral=True,
            )
            return False
        return True

    async def previous_page(self, interaction: discord.Interaction) -> None:
        await self._change_page(interaction, -1)

    async def next_page(self, interaction: discord.Interaction) -> None:
        await self._change_page(interaction, 1)

    async def refresh(self, interaction: discord.Interaction) -> None:
        await self._render_latest(interaction)

    async def _change_page(
        self, interaction: discord.Interaction, offset: int
    ) -> None:
        await self._render_latest(interaction, offset=offset)

    async def _render_latest(
        self, interaction: discord.Interaction, offset: int = 0
    ) -> None:
        guild = interaction.guild
        entries = self.system._leaderboard_entries(guild)
        if not entries:
            self.page = 1
            self.page_count = 0
            self.stop()
            return await interaction.response.edit_message(
                content="ยังไม่มีสมาชิกที่ได้รับ XP ในเซิร์ฟเวอร์นี้",
                embed=None,
                view=None,
            )

        self.page_count = math.ceil(len(entries) / LEADERBOARD_PAGE_SIZE)
        self.page = min(max(self.page + offset, 1), self.page_count)
        self.previous_button.disabled = self.page <= 1
        self.next_button.disabled = self.page >= self.page_count
        self.refresh_button.disabled = False
        await interaction.response.edit_message(
            content=None,
            embed=self.system._build_leaderboard_embed(
                guild, entries, self.page
            ),
            view=self,
            allowed_mentions=discord.AllowedMentions.none(),
        )


class LevelingSystem:
    def __init__(self, bot, config_file: str = "bot_config.json"):
        self.bot = bot
        self.config_file = config_file
        config = load_document("bot_config", config_file, {})
        if not isinstance(config, dict):
            config = {}

        raw_leveling = config.get("leveling", {})
        self.leveling_configs = raw_leveling if isinstance(raw_leveling, dict) else {}
        raw_directory = config.get("bot_directory", {})
        self.bot_directory_configs = (
            raw_directory if isinstance(raw_directory, dict) else {}
        )

        raw_data = load_document("level_data", LEVEL_DATA_FILE, {})
        self.level_data = raw_data if isinstance(raw_data, dict) else {}
        self._data_lock = asyncio.Lock()
        self._profile_lock = asyncio.Lock()
        self._bot_directory_locks: dict[int, asyncio.Lock] = {}
        self._voice_xp_last_tick: dict[tuple[int, int], float] = {}
        self._voice_task: asyncio.Task | None = None
        self._pending_level_data: dict | None = None
        self._level_data_save_event = asyncio.Event()
        self._level_data_save_task: asyncio.Task | None = None
        self._level_data_save_closing = False
        self.last_level_data_save_error: Exception | None = None

    def register(self) -> None:
        self._register_commands()

    def start(self) -> None:
        if self._voice_task is None or self._voice_task.done():
            self._voice_task = asyncio.create_task(self._voice_xp_loop())

    def _save_config_sections(self) -> None:
        config = load_document("bot_config", self.config_file, {})
        config["leveling"] = self.leveling_configs
        config["bot_directory"] = self.bot_directory_configs
        save_document("bot_config", config)

    async def _save_level_data(self, data: dict) -> None:
        await save_document_async("level_data", data)

    def _safe_save_level_data(self) -> None:
        # Snapshot on the event loop so the worker never sees a document being
        # mutated while it serializes or sends it to PostgreSQL.
        self._pending_level_data = copy.deepcopy(self.level_data)
        if (
            self._level_data_save_task is None
            or self._level_data_save_task.done()
        ):
            self._level_data_save_task = asyncio.create_task(
                self._persist_level_data()
            )
        self._level_data_save_event.set()

    async def _persist_level_data(self) -> None:
        retry_delay = 1
        while True:
            await self._level_data_save_event.wait()
            self._level_data_save_event.clear()
            snapshot = self._pending_level_data
            self._pending_level_data = None

            if snapshot is None:
                if self._level_data_save_closing:
                    return
                continue

            try:
                await self._save_level_data(snapshot)
            except asyncio.CancelledError:
                if self._pending_level_data is None:
                    self._pending_level_data = snapshot
                self._level_data_save_event.set()
                raise
            except Exception as error:
                self.last_level_data_save_error = error
                print(
                    "leveling: failed to save XP data; retaining the latest "
                    f"snapshot and retrying: {error}"
                )
                # A newer snapshot, if present, already includes this failed
                # document's XP updates and should take precedence.
                if self._pending_level_data is None:
                    self._pending_level_data = snapshot
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
                self._level_data_save_event.set()
                continue

            self.last_level_data_save_error = None
            retry_delay = 1
            if self._pending_level_data is not None:
                self._level_data_save_event.set()
            elif self._level_data_save_closing:
                return

    async def close(self) -> None:
        """Stop background XP work and wait until the latest state is durable."""
        if self._voice_task is not None and not self._voice_task.done():
            self._voice_task.cancel()
            try:
                await self._voice_task
            except asyncio.CancelledError:
                pass

        self._level_data_save_closing = True
        if self._pending_level_data is not None and (
            self._level_data_save_task is None
            or self._level_data_save_task.done()
        ):
            self._level_data_save_task = asyncio.create_task(
                self._persist_level_data()
            )
        if (
            self._level_data_save_task is not None
            and not self._level_data_save_task.done()
        ):
            self._level_data_save_event.set()
            await self._level_data_save_task

    def _leveling_config(self, guild_id: int) -> dict:
        raw = self.leveling_configs.get(str(guild_id), {})
        if not isinstance(raw, dict):
            raw = {}
        levelup_style = raw.get("levelup_style", {})
        profile_style = raw.get("profile_style", {})
        level_rewards = raw.get("level_rewards", {})
        if not isinstance(levelup_style, dict):
            levelup_style = {}
        if not isinstance(profile_style, dict):
            profile_style = {}
        if not isinstance(level_rewards, dict):
            level_rewards = {}
        return {
            "levelup_channel_id": raw.get("levelup_channel_id"),
            "profile_channel_id": raw.get("profile_channel_id"),
            "levelup_style": {**LEVELUP_STYLE_DEFAULTS, **levelup_style},
            "profile_style": {**PROFILE_STYLE_DEFAULTS, **profile_style},
            "level_rewards": level_rewards,
        }

    def _record(self, guild_id: int, user_id: int) -> dict:
        guild_records = self.level_data.setdefault(str(guild_id), {})
        record = guild_records.setdefault(
            str(user_id),
            {
                "xp": 0,
                "last_message_xp": 0,
                "last_reaction_xp": 0,
                "reaction_message_ids": [],
                "profile_message_id": None,
                "profile_channel_id": None,
                "profile_updated_at": 0,
            },
        )
        if not isinstance(record, dict):
            record = {"xp": 0}
            guild_records[str(user_id)] = record
        record.setdefault("xp", 0)
        record.setdefault("last_message_xp", 0)
        record.setdefault("last_reaction_xp", 0)
        record.setdefault("reaction_message_ids", [])
        record.setdefault("profile_message_id", None)
        record.setdefault("profile_channel_id", None)
        record.setdefault("profile_updated_at", 0)
        return record

    @staticmethod
    def _level_values(total_xp: int) -> tuple[int, int, int, int, int]:
        total_xp = max(0, int(total_xp))
        level = math.isqrt(total_xp // LEVEL_XP_BASE)
        current_floor = LEVEL_XP_BASE * level * level
        next_level_xp = LEVEL_XP_BASE * (level + 1) * (level + 1)
        into_level = total_xp - current_floor
        needed = next_level_xp - current_floor
        progress = max(0, min(100, int(into_level * 100 / needed)))
        return level, current_floor, next_level_xp, into_level, progress

    def _rank(self, guild_id: int, user_id: int, total_xp: int) -> int:
        records = self.level_data.get(str(guild_id), {})
        higher = 0
        if isinstance(records, dict):
            for other_id, record in records.items():
                if str(other_id) == str(user_id) or not isinstance(record, dict):
                    continue
                try:
                    if int(record.get("xp", 0)) > total_xp:
                        higher += 1
                except (TypeError, ValueError):
                    continue
        return higher + 1

    def _leaderboard_entries(
        self, guild: discord.Guild
    ) -> list[tuple[discord.Member, int]]:
        records = self.level_data.get(str(guild.id), {})
        if not isinstance(records, dict):
            return []

        entries: list[tuple[discord.Member, int]] = []
        for raw_user_id, record in records.items():
            if not isinstance(record, dict):
                continue
            try:
                user_id = int(raw_user_id)
                total_xp = max(0, int(record.get("xp", 0)))
            except (TypeError, ValueError):
                continue
            if total_xp <= 0:
                continue

            member = guild.get_member(user_id)
            if member is None or member.bot:
                continue
            entries.append((member, total_xp))

        entries.sort(
            key=lambda item: (
                -item[1],
                item[0].display_name.casefold(),
                item[0].id,
            )
        )
        return entries

    def _build_leaderboard_embed(
        self,
        guild: discord.Guild,
        entries: list[tuple[discord.Member, int]],
        page: int,
    ) -> discord.Embed:
        page_count = math.ceil(len(entries) / LEADERBOARD_PAGE_SIZE)
        start = (page - 1) * LEADERBOARD_PAGE_SIZE
        page_entries = entries[start : start + LEADERBOARD_PAGE_SIZE]
        rank_by_xp: dict[int, int] = {}
        for position, (_, total_xp) in enumerate(entries, start=1):
            rank_by_xp.setdefault(total_xp, position)
        lines = []
        for member, total_xp in page_entries:
            rank = rank_by_xp[total_xp]
            level = self._level_values(total_xp)[0]
            lines.append(
                f"**#{rank}** {member.mention} — "
                f"เลเวล **{level}** • **{total_xp:,} XP**"
            )

        embed = discord.Embed(
            title=f"🏆 อันดับ XP — {guild.name}"[:256],
            description="\n".join(lines),
            color=0x5865F2,
        )
        embed.set_footer(
            text=f"หน้า {page}/{page_count} • สมาชิกที่มี XP {len(entries)} คน"
        )
        return embed

    @staticmethod
    def _render(template: str, values: dict[str, str]) -> str:
        result = str(template or "")
        for key, value in values.items():
            result = result.replace("{" + key + "}", str(value))
        return result

    def _build_embed(
        self,
        guild: discord.Guild,
        member: discord.Member,
        total_xp: int,
        style: dict,
    ) -> discord.Embed:
        level, current_floor, next_level_xp, into_level, progress = (
            self._level_values(total_xp)
        )
        rank = self._rank(guild.id, member.id, total_xp)
        needed = max(1, next_level_xp - current_floor)
        bar_width = 12
        filled = min(bar_width, int(progress * bar_width / 100))
        progress_bar = "▰" * filled + "▱" * (bar_width - filled)
        values = {
            "mention": member.mention,
            "username": member.name,
            "display_name": member.display_name,
            "server": guild.name,
            "level": str(level),
            "xp": str(total_xp),
            "next_xp": str(next_level_xp),
            "rank": str(rank),
            "progress": f"{progress}%",
        }
        color_text = str(style.get("color", "5865F2")).lstrip("#")
        if len(color_text) == 3:
            color_text = "".join(char * 2 for char in color_text)
        if not re.fullmatch(r"[0-9a-fA-F]{6}", color_text):
            color_text = "5865F2"

        embed = discord.Embed(
            title=self._render(style.get("title", ""), values)[:256]
            or "🏆 เลเวล",
            description=self._render(style.get("description", ""), values)[:4096],
            color=int(color_text, 16),
        )
        embed.set_author(
            name=member.display_name,
            icon_url=member.display_avatar.url,
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        image_url = str(style.get("image_url", "")).strip()
        if re.match(r"^https?://", image_url, re.IGNORECASE):
            embed.set_image(url=image_url)
        embed.add_field(name="⭐ เลเวล", value=f"**{level}**", inline=True)
        embed.add_field(
            name="✨ XP ทั้งหมด", value=f"**{total_xp}**", inline=True
        )
        embed.add_field(
            name="📈 ความคืบหน้า",
            value=f"{progress_bar}  {into_level}/{needed} XP ({progress}%)",
            inline=False,
        )
        embed.add_field(name="🏅 อันดับ", value=f"#{rank}", inline=True)
        footer = self._render(style.get("footer", ""), values)[:2048]
        if footer:
            embed.set_footer(text=footer)
        return embed

    def _can_manage(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            return False
        permissions = getattr(interaction.user, "guild_permissions", None)
        return bool(
            permissions
            and (permissions.manage_guild or permissions.administrator)
        )

    @staticmethod
    def _role_assignment_error(
        guild: discord.Guild,
        role: discord.Role,
        member: discord.Member | None = None,
    ) -> str | None:
        me = guild.me
        if me is None:
            return "ไม่พบข้อมูลยศของบอทในเซิร์ฟเวอร์"
        if not me.guild_permissions.manage_roles:
            return "บอทต้องมีสิทธิ์ Manage Roles"
        if role.guild.id != guild.id:
            return "ยศนี้ไม่ได้อยู่ในเซิร์ฟเวอร์ปัจจุบัน"
        if role.is_default():
            return "ไม่สามารถใช้ @everyone เป็นยศรางวัลได้"
        if role.managed:
            return "ไม่สามารถมอบยศที่จัดการโดยบอทหรือการเชื่อมต่อได้"
        if me.top_role <= role:
            return "ยศของบอทต้องอยู่สูงกว่ายศรางวัล"
        if member is not None:
            if member.id == guild.owner_id:
                return "Discord ไม่อนุญาตให้บอทเปลี่ยนยศของเจ้าของเซิร์ฟเวอร์"
            if member.top_role >= me.top_role:
                return "ยศสูงสุดของสมาชิกต้องอยู่ต่ำกว่ายศสูงสุดของบอท"
        return None

    @staticmethod
    def _channel_ready(
        channel: discord.TextChannel, guild: discord.Guild, needs_history=False
    ) -> bool:
        me = guild.me
        if me is None:
            return False
        permissions = channel.permissions_for(me)
        return bool(
            permissions.view_channel
            and permissions.send_messages
            and permissions.embed_links
            and (not needs_history or permissions.read_message_history)
        )

    @staticmethod
    def _attachment_url(image: discord.Attachment | None) -> tuple[str, str | None]:
        if image is None:
            return "", None
        valid_extensions = (".png", ".jpg", ".jpeg", ".webp", ".gif")
        is_image = (image.content_type or "").lower().startswith(
            "image/"
        ) or image.filename.lower().endswith(valid_extensions)
        if not is_image:
            return "", "❌ ไฟล์ที่แนบต้องเป็นภาพ เช่น PNG, JPG, WEBP หรือ GIF"
        return image.url, None

    async def award_message(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot:
            return
        content = (message.content or "").strip()
        prefix = self.bot.command_prefix
        if isinstance(prefix, str) and content.startswith(prefix):
            return
        if len(re.sub(r"\s+", "", content)) < 4 and not message.attachments:
            return

        now = time.time()
        async with self._data_lock:
            record = self._record(message.guild.id, message.author.id)
            try:
                last_award = float(record.get("last_message_xp", 0))
            except (TypeError, ValueError):
                last_award = 0
            if now - last_award < MESSAGE_XP_COOLDOWN:
                return
            record["last_message_xp"] = now
            self._safe_save_level_data()

        await self._award_xp(
            message.guild,
            message.author,
            random.randint(15, 25),
        )

    async def award_reaction(self, payload) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        member = payload.member or guild.get_member(payload.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(payload.user_id)
            except discord.HTTPException:
                return
        if member.bot:
            return

        channel = guild.get_channel_or_thread(payload.channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(payload.channel_id)
            except discord.HTTPException:
                return
        try:
            message = await channel.fetch_message(payload.message_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return
        if message.author.id == member.id:
            return

        now = time.time()
        message_id = str(payload.message_id)
        async with self._data_lock:
            record = self._record(guild.id, member.id)
            recent_ids = record.get("reaction_message_ids", [])
            if not isinstance(recent_ids, list):
                recent_ids = []
            if message_id in recent_ids:
                return
            try:
                last_award = float(record.get("last_reaction_xp", 0))
            except (TypeError, ValueError):
                last_award = 0
            if now - last_award < REACTION_XP_COOLDOWN:
                return
            recent_ids.append(message_id)
            record["reaction_message_ids"] = recent_ids[-500:]
            record["last_reaction_xp"] = now
            self._safe_save_level_data()

        await self._award_xp(guild, member, random.randint(5, 10))

    async def _award_xp(
        self, guild: discord.Guild, member: discord.Member, amount: int
    ) -> None:
        if amount <= 0 or member.bot:
            return
        async with self._data_lock:
            record = self._record(guild.id, member.id)
            try:
                previous_xp = max(0, int(record.get("xp", 0)))
            except (TypeError, ValueError):
                previous_xp = 0
            previous_level = self._level_values(previous_xp)[0]
            total_xp = previous_xp + int(amount)
            new_level = self._level_values(total_xp)[0]
            record["xp"] = total_xp
            self._safe_save_level_data()

        leveled_up = new_level > previous_level
        if leveled_up:
            await self._award_level_rewards(
                guild, member, previous_level, new_level
            )
            await self._send_levelup(guild, member, total_xp)
        await self._update_profile_card(guild, member, force=leveled_up)

    async def _award_level_rewards(
        self,
        guild: discord.Guild,
        member: discord.Member,
        previous_level: int,
        new_level: int,
    ) -> None:
        if new_level <= previous_level:
            return
        guild_config = self.leveling_configs.get(str(guild.id), {})
        if not isinstance(guild_config, dict):
            return
        rewards = guild_config.get("level_rewards", {})
        if not isinstance(rewards, dict):
            return

        crossed_rewards: list[tuple[int, int]] = []
        for raw_level, raw_role_id in rewards.items():
            try:
                required_level = int(raw_level)
                role_id = int(raw_role_id)
            except (TypeError, ValueError):
                continue
            if previous_level < required_level <= new_level:
                crossed_rewards.append((required_level, role_id))

        awarded_role_ids: set[int] = set()
        for required_level, role_id in sorted(crossed_rewards):
            if role_id in awarded_role_ids:
                continue
            awarded_role_ids.add(role_id)
            role = guild.get_role(role_id)
            if role is None:
                print(
                    f"leveling: reward role {role_id} for level "
                    f"{required_level} no longer exists in guild {guild.id}"
                )
                continue
            if role in member.roles:
                continue
            error = self._role_assignment_error(guild, role, member)
            if error:
                print(
                    f"leveling: could not award role {role.id} to member "
                    f"{member.id} in guild {guild.id}: {error}"
                )
                continue
            try:
                await member.add_roles(
                    role,
                    reason=f"Reached level reward milestone {required_level}",
                )
            except discord.Forbidden as error:
                print(
                    f"leveling: permission denied awarding role {role.id} "
                    f"to member {member.id} in guild {guild.id}: {error}"
                )
            except discord.HTTPException as error:
                print(
                    f"leveling: failed to award role {role.id} to member "
                    f"{member.id} in guild {guild.id}: {error}"
                )

    async def _send_levelup(
        self, guild: discord.Guild, member: discord.Member, total_xp: int
    ) -> None:
        config = self._leveling_config(guild.id)
        channel_id = config.get("levelup_channel_id")
        channel = guild.get_channel(int(channel_id)) if channel_id else None
        if channel is None:
            return
        try:
            embed = self._build_embed(
                guild, member, total_xp, config["levelup_style"]
            )
            await channel.send(
                content=member.mention,
                embed=embed,
                allowed_mentions=discord.AllowedMentions(
                    users=True, roles=False, everyone=False
                ),
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            print(f"leveling: could not send level-up in guild {guild.id}: {error}")

    async def _update_profile_card(
        self,
        guild: discord.Guild,
        member: discord.Member,
        force: bool = False,
    ) -> None:
        config = self._leveling_config(guild.id)
        channel_id = config.get("profile_channel_id")
        if not channel_id:
            return
        channel = guild.get_channel(int(channel_id))
        if channel is None or not isinstance(channel, discord.TextChannel):
            return

        async with self._profile_lock:
            record = self._record(guild.id, member.id)
            try:
                last_update = float(record.get("profile_updated_at", 0))
            except (TypeError, ValueError):
                last_update = 0
            now = time.time()
            if not force and now - last_update < PROFILE_UPDATE_COOLDOWN:
                return

            old_channel_id = record.get("profile_channel_id")
            old_message_id = record.get("profile_message_id")
            if old_channel_id and int(old_channel_id) != channel.id:
                old_channel = guild.get_channel(int(old_channel_id))
                if old_channel is not None and old_message_id:
                    try:
                        old_message = await old_channel.fetch_message(
                            int(old_message_id)
                        )
                        if old_message.author.id == self.bot.user.id:
                            await old_message.delete(
                                reason="ย้ายห้องการ์ด XP"
                            )
                    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                        pass
                record["profile_message_id"] = None

            record["profile_channel_id"] = channel.id
            record["profile_updated_at"] = now
            self._safe_save_level_data()

            try:
                message = None
                message_id = record.get("profile_message_id")
                if message_id:
                    try:
                        message = await channel.fetch_message(int(message_id))
                    except discord.NotFound:
                        message = None

                total_xp = max(0, int(record.get("xp", 0)))
                embed = self._build_embed(
                    guild, member, total_xp, config["profile_style"]
                )
                if message is None:
                    message = await channel.send(
                        embed=embed,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                else:
                    await message.edit(
                        embed=embed,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                record["profile_message_id"] = message.id
                record["profile_channel_id"] = channel.id
                self._safe_save_level_data()
            except (discord.Forbidden, discord.HTTPException) as error:
                print(
                    f"leveling: could not update profile for "
                    f"{member.id} in guild {guild.id}: {error}"
                )

    async def sync_existing_profile_cards(self, guild: discord.Guild) -> None:
        records = self.level_data.get(str(guild.id), {})
        if not isinstance(records, dict):
            return
        for user_id, record in list(records.items()):
            if not isinstance(record, dict):
                continue
            try:
                total_xp = int(record.get("xp", 0) or 0)
            except (TypeError, ValueError):
                continue
            if total_xp <= 0:
                continue
            try:
                numeric_user_id = int(user_id)
            except (TypeError, ValueError):
                continue
            member = guild.get_member(numeric_user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(numeric_user_id)
                except discord.HTTPException:
                    continue
            if member.bot:
                continue
            await self._update_profile_card(guild, member, force=True)

    def _sync_voice_channel(self, channel, now: float | None = None) -> None:
        if channel is None or getattr(channel, "guild", None) is None:
            return
        now = now or time.time()
        channel_members = list(getattr(channel, "members", []))
        eligible_members = [
            member
            for member in channel_members
            if not member.bot
            and member.voice is not None
            and not member.voice.deaf
            and not member.voice.self_deaf
        ]
        group_is_active = len(eligible_members) >= 2
        for member in channel_members:
            key = (channel.guild.id, member.id)
            if group_is_active and member in eligible_members:
                self._voice_xp_last_tick.setdefault(key, now)
            else:
                self._voice_xp_last_tick.pop(key, None)

    async def handle_voice_state(
        self, member: discord.Member, before, after
    ) -> None:
        if member.guild is None:
            return
        now = time.time()
        if before.channel != after.channel and before.channel is not None:
            self._voice_xp_last_tick.pop((member.guild.id, member.id), None)
            self._sync_voice_channel(before.channel, now)
        if after.channel is not None:
            self._sync_voice_channel(after.channel, now)
        elif before.channel is not None:
            self._sync_voice_channel(before.channel, now)

    async def _voice_xp_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                now = time.time()
                eligible: dict[
                    tuple[int, int], tuple[discord.Guild, discord.Member]
                ] = {}
                for guild in self.bot.guilds:
                    channels = list(guild.voice_channels) + list(
                        guild.stage_channels
                    )
                    for channel in channels:
                        members = [
                            member
                            for member in channel.members
                            if not member.bot
                            and member.voice is not None
                            and not member.voice.deaf
                            and not member.voice.self_deaf
                        ]
                        if len(members) < 2:
                            continue
                        for member in members:
                            eligible[(guild.id, member.id)] = (guild, member)
                            self._voice_xp_last_tick.setdefault(
                                (guild.id, member.id), now
                            )

                for key in list(self._voice_xp_last_tick):
                    if key not in eligible:
                        self._voice_xp_last_tick.pop(key, None)

                for key, (guild, member) in eligible.items():
                    last_tick = self._voice_xp_last_tick.get(key, now)
                    full_minutes = int((now - last_tick) // VOICE_XP_INTERVAL)
                    if full_minutes <= 0:
                        continue
                    self._voice_xp_last_tick[key] = (
                        last_tick + full_minutes * VOICE_XP_INTERVAL
                    )
                    try:
                        await self._award_xp(guild, member, full_minutes * 2)
                    except Exception as error:
                        print(
                            f"leveling: voice XP failed for {member.id}: {error}"
                        )
            except Exception as error:
                print(f"leveling: voice XP loop failed: {error}")
            await asyncio.sleep(VOICE_XP_INTERVAL)

    @staticmethod
    def _normalize_bot_name(value: str) -> str:
        return re.sub(r"\s+", " ", str(value or "").strip()).casefold()

    def _names_in_bot_message(self, message: discord.Message) -> set[str]:
        names: set[str] = set()

        def add_candidate(value: str) -> None:
            value = str(value or "").strip()
            if not value:
                return
            value = re.sub(r"^[\s>*•\-🤖🆕]+", "", value)
            value = value.strip().strip("`*_ ")
            names.add(self._normalize_bot_name(value))
            if ":" in value or "：" in value:
                prefix, candidate = re.split(r"[:：]", value, maxsplit=1)
                if prefix.strip().casefold() in BOT_NAME_FIELD_ALIASES:
                    names.add(self._normalize_bot_name(candidate))

        for line in (message.content or "").splitlines():
            add_candidate(line)
        for embed in message.embeds:
            if embed.author and embed.author.name:
                add_candidate(embed.author.name)
            if embed.title:
                for line in embed.title.splitlines():
                    add_candidate(line)
            if embed.description:
                for line in embed.description.splitlines():
                    add_candidate(line)
            for field in embed.fields:
                if field.name.strip().casefold() in BOT_NAME_FIELD_ALIASES:
                    add_candidate(field.value)
        return {name for name in names if name}

    @staticmethod
    def _bot_message_text(message: discord.Message) -> str:
        parts = [message.content or ""]
        for embed in message.embeds:
            if embed.title:
                parts.append(embed.title)
            if embed.description:
                parts.append(embed.description)
            if embed.author and embed.author.name:
                parts.append(embed.author.name)
            for field in embed.fields:
                parts.extend((field.name, field.value))
        return "\n".join(parts)

    async def _existing_bot_names(
        self,
        channel: discord.TextChannel,
        known_names: set[str] | None = None,
    ) -> set[str]:
        names: set[str] = set()
        normalized_known = {
            self._normalize_bot_name(name) for name in (known_names or set())
        }
        normalized_known.discard("")
        async for message in channel.history(limit=None):
            names.update(self._names_in_bot_message(message))
            if normalized_known:
                searchable_text = self._normalize_bot_name(
                    self._bot_message_text(message)
                )
                for name in normalized_known:
                    name_pattern = (
                        r"(?<![\w])"
                        + re.escape(name)
                        + r"(?![\w])"
                    )
                    if re.search(name_pattern, searchable_text):
                        names.add(name)
        return names

    async def _send_bot_entry(
        self, member: discord.Member, channel: discord.TextChannel
    ) -> None:
        embed = discord.Embed(
            title="🤖 บอทเข้าร่วมเซิร์ฟเวอร์",
            description=f"มีบอทเข้าร่วม **{member.guild.name}**",
            color=0x5865F2,
        )
        embed.set_author(
            name=member.name,
            icon_url=member.display_avatar.url,
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(
            name=BOT_DIRECTORY_MARKER_FIELD,
            value=member.name,
            inline=True,
        )
        embed.add_field(name="เซิร์ฟเวอร์", value=member.guild.name, inline=True)
        embed.set_footer(text=f"Bot ID: {member.id}")
        await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    def _bot_directory_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._bot_directory_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._bot_directory_locks[guild_id] = lock
        return lock

    async def handle_member_join(self, member: discord.Member) -> None:
        if not member.bot:
            return
        config = self.bot_directory_configs.get(str(member.guild.id), {})
        if not isinstance(config, dict) or not config.get("enabled", True):
            return
        channel_id = config.get("channel_id")
        channel = (
            member.guild.get_channel(int(channel_id))
            if channel_id
            else None
        )
        if not isinstance(channel, discord.TextChannel):
            return

        async with self._bot_directory_lock(member.guild.id):
            try:
                name = self._normalize_bot_name(member.name)
                existing_names = await self._existing_bot_names(
                    channel, {member.name}
                )
                if name in existing_names:
                    return
                await self._send_bot_entry(member, channel)
            except (discord.Forbidden, discord.HTTPException) as error:
                print(
                    f"bot directory: could not list {member.name} "
                    f"in guild {member.guild.id}: {error}"
                )

    async def _populate_bot_directory(
        self, guild: discord.Guild, channel: discord.TextChannel
    ) -> tuple[int, int, int]:
        added = skipped = failed = 0
        async with self._bot_directory_lock(guild.id):
            try:
                bot_members = sorted(
                    (member for member in guild.members if member.bot),
                    key=lambda member: (member.name.casefold(), member.id),
                )
                known_names = {member.name for member in bot_members}
                existing_names = await self._existing_bot_names(
                    channel, known_names
                )
            except (discord.Forbidden, discord.HTTPException) as error:
                print(f"bot directory: could not scan channel: {error}")
                return 0, 0, 1

            for member in bot_members:
                normalized = self._normalize_bot_name(member.name)
                if normalized in existing_names:
                    skipped += 1
                    continue
                try:
                    await self._send_bot_entry(member, channel)
                    existing_names.add(normalized)
                    added += 1
                except discord.Forbidden as error:
                    print(f"bot directory: missing send permission: {error}")
                    failed += 1
                    break
                except discord.HTTPException as error:
                    print(f"bot directory: send failed: {error}")
                    failed += 1
        return added, skipped, failed

    def _register_commands(self) -> None:
        @self.bot.tree.command(
            name="level_reward_setup",
            description="กำหนดยศรางวัลอัตโนมัติเมื่อสมาชิกถึงเลเวล",
        )
        @app_commands.guild_only()
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.describe(
            level="เลเวลที่ต้องถึงเพื่อรับยศนี้",
            role="ยศรางวัลที่บอทจะมอบให้",
        )
        async def level_reward_setup(
            interaction: discord.Interaction,
            level: app_commands.Range[int, 1],
            role: discord.Role,
        ):
            guild = interaction.guild
            if guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )
            if not self._can_manage(interaction):
                return await interaction.response.send_message(
                    "❌ ต้องมีสิทธิ์ Manage Server จึงตั้งค่ายศรางวัลได้",
                    ephemeral=True,
                )
            role_error = self._role_assignment_error(guild, role)
            if role_error:
                return await interaction.response.send_message(
                    f"❌ ตั้งค่ายศรางวัลไม่ได้: {role_error}",
                    ephemeral=True,
                )

            guild_key = str(guild.id)
            previous_config = self.leveling_configs.get(guild_key)
            config = (
                dict(previous_config)
                if isinstance(previous_config, dict)
                else {}
            )
            previous_rewards = config.get("level_rewards", {})
            rewards = (
                dict(previous_rewards)
                if isinstance(previous_rewards, dict)
                else {}
            )
            rewards[str(level)] = role.id
            config["level_rewards"] = rewards
            self.leveling_configs[guild_key] = config
            try:
                self._save_config_sections()
            except (OSError, json.JSONDecodeError, ValueError) as error:
                if previous_config is None:
                    self.leveling_configs.pop(guild_key, None)
                else:
                    self.leveling_configs[guild_key] = previous_config
                print(f"leveling: failed to save reward role: {error}")
                return await interaction.response.send_message(
                    "❌ บันทึกยศรางวัลไม่สำเร็จ กรุณาลองใหม่",
                    ephemeral=True,
                )

            await interaction.response.send_message(
                f"✅ ตั้งให้มอบ {role.mention} เมื่อสมาชิกถึงเลเวล {level} แล้ว",
                ephemeral=True,
            )

        @self.bot.tree.command(
            name="level_reward_list",
            description="ดูรายการยศรางวัลตามเลเวลของเซิร์ฟเวอร์",
        )
        @app_commands.guild_only()
        @app_commands.default_permissions(manage_guild=True)
        async def level_reward_list(interaction: discord.Interaction):
            guild = interaction.guild
            if guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )
            if not self._can_manage(interaction):
                return await interaction.response.send_message(
                    "❌ ต้องมีสิทธิ์ Manage Server จึงดูรายการยศรางวัลได้",
                    ephemeral=True,
                )

            rewards = self._leveling_config(guild.id)["level_rewards"]
            if not rewards:
                return await interaction.response.send_message(
                    "ยังไม่ได้ตั้งค่ายศรางวัลในเซิร์ฟเวอร์นี้",
                    ephemeral=True,
                )

            def reward_sort_key(item):
                raw_level = str(item[0])
                try:
                    return (0, int(raw_level), raw_level)
                except ValueError:
                    return (1, 0, raw_level)

            lines = []
            for raw_level, raw_role_id in sorted(
                rewards.items(), key=reward_sort_key
            ):
                level_label = str(raw_level)[:80]
                try:
                    role_id = int(raw_role_id)
                except (TypeError, ValueError):
                    role_label = "⚠️ ข้อมูลยศไม่ถูกต้อง"
                else:
                    role = guild.get_role(role_id)
                    role_label = (
                        role.mention
                        if role is not None
                        else f"⚠️ ไม่พบยศ (ID {role_id})"
                    )
                lines.append(f"• เลเวล {level_label} → {role_label}")

            heading = "**ยศรางวัลตามเลเวล**"
            messages = []
            current_message = heading
            for line in lines:
                if len(current_message) + len(line) + 1 > 1800:
                    messages.append(current_message)
                    current_message = heading
                current_message += f"\n{line}"
            messages.append(current_message)

            allowed_mentions = discord.AllowedMentions.none()
            await interaction.response.send_message(
                messages[0],
                ephemeral=True,
                allowed_mentions=allowed_mentions,
            )
            for message in messages[1:]:
                await interaction.followup.send(
                    message,
                    ephemeral=True,
                    allowed_mentions=allowed_mentions,
                )

        @self.bot.tree.command(
            name="level_reward_remove",
            description="ลบการตั้งค่ายศรางวัลของเลเวลที่ระบุ",
        )
        @app_commands.guild_only()
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.describe(level="เลเวลที่ต้องการลบการตั้งค่ายศ")
        async def level_reward_remove(
            interaction: discord.Interaction,
            level: app_commands.Range[int, 1],
        ):
            guild = interaction.guild
            if guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )
            if not self._can_manage(interaction):
                return await interaction.response.send_message(
                    "❌ ต้องมีสิทธิ์ Manage Server จึงลบยศรางวัลได้",
                    ephemeral=True,
                )

            guild_key = str(guild.id)
            previous_config = self.leveling_configs.get(guild_key)
            config = (
                dict(previous_config)
                if isinstance(previous_config, dict)
                else {}
            )
            previous_rewards = config.get("level_rewards", {})
            rewards = (
                dict(previous_rewards)
                if isinstance(previous_rewards, dict)
                else {}
            )
            if str(level) not in rewards:
                return await interaction.response.send_message(
                    f"ไม่พบการตั้งค่ายศรางวัลสำหรับเลเวล {level}",
                    ephemeral=True,
                )

            rewards.pop(str(level))
            config["level_rewards"] = rewards
            self.leveling_configs[guild_key] = config
            try:
                self._save_config_sections()
            except (OSError, json.JSONDecodeError, ValueError) as error:
                if previous_config is None:
                    self.leveling_configs.pop(guild_key, None)
                else:
                    self.leveling_configs[guild_key] = previous_config
                print(
                    f"leveling: failed to remove reward for level {level}: {error}"
                )
                return await interaction.response.send_message(
                    "❌ บันทึกการลบยศรางวัลไม่สำเร็จ กรุณาลองใหม่",
                    ephemeral=True,
                )

            await interaction.response.send_message(
                f"✅ ลบการตั้งค่ายศรางวัลของเลเวล {level} แล้ว",
                ephemeral=True,
            )

        @self.bot.tree.command(
            name="level_setup",
            description="เลือกห้องและตกแต่งการ์ดประกาศเลเวลอัป",
        )
        @app_commands.guild_only()
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.describe(
            channel="ห้องสำหรับประกาศเมื่อสมาชิกเลเวลอัป",
            image="อัปโหลดภาพตกแต่งการ์ด (ไม่บังคับ)",
        )
        async def level_setup(
            interaction: discord.Interaction,
            channel: discord.TextChannel,
            image: discord.Attachment | None = None,
        ):
            if interaction.guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )
            if not self._can_manage(interaction):
                return await interaction.response.send_message(
                    "❌ ต้องมีสิทธิ์ Manage Server จึงตั้งค่าระบบเลเวลได้",
                    ephemeral=True,
                )
            if not self._channel_ready(channel, interaction.guild):
                return await interaction.response.send_message(
                    "❌ บอทต้องมีสิทธิ์ดูห้อง ส่งข้อความ และฝังลิงก์ในห้องนี้",
                    ephemeral=True,
                )
            uploaded_url, upload_error = self._attachment_url(image)
            if upload_error:
                return await interaction.response.send_message(
                    upload_error, ephemeral=True
                )
            config = self._leveling_config(interaction.guild.id)
            await interaction.response.send_modal(
                XPStyleModal(
                    self,
                    interaction.guild.id,
                    channel,
                    "levelup",
                    config["levelup_style"],
                    uploaded_image_url=uploaded_url,
                )
            )

        @self.bot.tree.command(
            name="xp_profile_setup",
            description="เลือกห้องและตกแต่งการ์ด XP ประจำตัวสมาชิก",
        )
        @app_commands.guild_only()
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.describe(
            channel="ห้องสำหรับการ์ด XP แยกคน",
            image="อัปโหลดภาพตกแต่งการ์ด (ไม่บังคับ)",
        )
        async def xp_profile_setup(
            interaction: discord.Interaction,
            channel: discord.TextChannel,
            image: discord.Attachment | None = None,
        ):
            if interaction.guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )
            if not self._can_manage(interaction):
                return await interaction.response.send_message(
                    "❌ ต้องมีสิทธิ์ Manage Server จึงตั้งค่าการ์ด XP ได้",
                    ephemeral=True,
                )
            if not self._channel_ready(channel, interaction.guild):
                return await interaction.response.send_message(
                    "❌ บอทต้องมีสิทธิ์ดูห้อง ส่งข้อความ และฝังลิงก์ในห้องนี้",
                    ephemeral=True,
                )
            uploaded_url, upload_error = self._attachment_url(image)
            if upload_error:
                return await interaction.response.send_message(
                    upload_error, ephemeral=True
                )
            config = self._leveling_config(interaction.guild.id)
            await interaction.response.send_modal(
                XPStyleModal(
                    self,
                    interaction.guild.id,
                    channel,
                    "profile",
                    config["profile_style"],
                    uploaded_image_url=uploaded_url,
                )
            )

        @self.bot.tree.command(
            name="level",
            description="ดูเลเวลและ XP ของตัวเองหรือสมาชิก",
        )
        @app_commands.guild_only()
        @app_commands.describe(member="สมาชิกที่ต้องการดู (ไม่เลือก = ดูตัวเอง)")
        async def level(
            interaction: discord.Interaction,
            member: discord.Member | None = None,
        ):
            guild = interaction.guild
            if guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )
            target = member or interaction.user
            record = self._record(guild.id, target.id)
            try:
                total_xp = max(0, int(record.get("xp", 0)))
            except (TypeError, ValueError):
                total_xp = 0
            config = self._leveling_config(guild.id)
            embed = self._build_embed(
                guild, target, total_xp, config["profile_style"]
            )
            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )

        @self.bot.tree.command(
            name="leaderboard",
            description="ดูอันดับ XP ของสมาชิกในเซิร์ฟเวอร์นี้",
        )
        @app_commands.guild_only()
        @app_commands.describe(page="หน้าที่ต้องการดู (แสดงหน้าละ 10 คน)")
        async def leaderboard(
            interaction: discord.Interaction,
            page: app_commands.Range[int, 1] = 1,
        ):
            guild = interaction.guild
            if guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )

            await interaction.response.defer(thinking=True)
            if not guild.chunked:
                try:
                    await guild.chunk(cache=True)
                except discord.HTTPException as error:
                    print(
                        f"leveling: could not load members for guild "
                        f"{guild.id}: {error}"
                    )
                    return await interaction.edit_original_response(
                        content="❌ โหลดรายชื่อสมาชิกไม่สำเร็จ กรุณาลองใหม่"
                    )

            entries = self._leaderboard_entries(guild)
            if not entries:
                return await interaction.edit_original_response(
                    content="ยังไม่มีสมาชิกที่ได้รับ XP ในเซิร์ฟเวอร์นี้"
                )

            page_count = math.ceil(len(entries) / LEADERBOARD_PAGE_SIZE)
            if page > page_count:
                return await interaction.edit_original_response(
                    content=(
                        f"ไม่มีหน้านี้ อันดับ XP มีทั้งหมด {page_count} หน้า "
                        f"ใช้ `/leaderboard page:1` ถึง `{page_count}`"
                    )
                )

            embed = self._build_leaderboard_embed(guild, entries, page)
            await interaction.edit_original_response(
                content=None,
                embed=embed,
                view=LeaderboardView(self, guild.id, page, page_count),
                allowed_mentions=discord.AllowedMentions.none(),
            )

        @self.bot.tree.command(
            name="bot_list_setup",
            description="เลือกห้องรายชื่อบอทและเพิ่มบอทที่อยู่ในเซิร์ฟเวอร์",
        )
        @app_commands.guild_only()
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.describe(channel="ห้องสำหรับประกาศรายชื่อบอท")
        async def bot_list_setup(
            interaction: discord.Interaction,
            channel: discord.TextChannel,
        ):
            guild = interaction.guild
            if guild is None:
                return await interaction.response.send_message(
                    "❌ ใช้คำสั่งนี้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
                )
            if not self._can_manage(interaction):
                return await interaction.response.send_message(
                    "❌ ต้องมีสิทธิ์ Manage Server จึงตั้งค่าห้องรายชื่อบอทได้",
                    ephemeral=True,
                )
            if not self._channel_ready(channel, guild, needs_history=True):
                return await interaction.response.send_message(
                    "❌ บอทต้องมีสิทธิ์ดูห้อง อ่านประวัติ ส่งข้อความ และฝังลิงก์",
                    ephemeral=True,
                )

            await interaction.response.defer(ephemeral=True, thinking=True)
            self.bot_directory_configs[str(guild.id)] = {
                "enabled": True,
                "channel_id": channel.id,
            }
            try:
                self._save_config_sections()
            except (OSError, json.JSONDecodeError, ValueError) as error:
                print(f"bot directory: could not save setup: {error}")
                return await interaction.edit_original_response(
                    content="❌ บันทึกการตั้งค่าห้องรายชื่อบอทไม่สำเร็จ"
                )

            try:
                if not guild.chunked:
                    await guild.chunk(cache=True)
            except discord.HTTPException as error:
                print(f"bot directory: could not load full member list: {error}")

            added, skipped, failed = await self._populate_bot_directory(
                guild, channel
            )
            result = (
                f"✅ ตั้งห้องรายชื่อบอทเป็น {channel.mention} แล้ว\n"
                f"เพิ่มบอทที่มีอยู่ {added} รายชื่อ | "
                f"ข้ามชื่อซ้ำ {skipped} รายชื่อ"
            )
            if failed:
                result += f"\n⚠️ ส่งไม่สำเร็จ {failed} รายการ"
            result += "\nบอทที่เข้ามาใหม่จะถูกตรวจชื่อก่อนโพสต์ เพื่อไม่ให้ซ้ำ"
            await interaction.edit_original_response(content=result)


