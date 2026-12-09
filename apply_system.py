"""Role application and verification workflow for the Discord bot."""
import time
from typing import Callable
import discord
from discord import app_commands
from discord.ext import commands
from bot_persistence import load_document, save_document
PANELS_FILE = "apply_panels.json"
APPLICATIONS_FILE = "pending_applications.json"
_STATE_KEYS = {
    PANELS_FILE: "apply_panels",
    APPLICATIONS_FILE: "pending_applications",
}
MAX_QUESTIONS = 5
def _load(path: str) -> dict:
    return load_document(_STATE_KEYS[path], path, {})
def _save(path: str, data: dict):
    save_document(_STATE_KEYS[path], data)
panels = _load(PANELS_FILE)
applications = _load(APPLICATIONS_FILE)
_bot: commands.Bot | None = None
_owner_ids: set[int] = set()
_log_channel_getter: Callable[[], int | None] = lambda: None
def _is_manager(user: discord.Member) -> bool:
    permissions = getattr(user, "guild_permissions", None)
    return user.id in _owner_ids or bool(permissions and permissions.administrator)
def _can_review(user: discord.Member, panel: dict) -> bool:
    if _is_manager(user):
        return True
    role_id = panel.get("approver_role_id")
    return bool(role_id and any(role.id == role_id for role in user.roles))
def _log(text: str):
    if not _bot:
        return
    channel_id = _log_channel_getter()
    channel = _bot.get_channel(channel_id) if channel_id else None
    if channel:
        return channel.send(text)
    return None
class ApplyOpenView(discord.ui.View):
    def __init__(self, panel_id: str, label: str = "สมัคร"):
        super().__init__(timeout=None)
        self.panel_id = panel_id
        button = discord.ui.Button(
            label=label[:80] or "สมัคร",
            style=discord.ButtonStyle.success,
            emoji="✅",
            custom_id=f"apply:open:{panel_id}",
        )
        button.callback = self.open_modal
        self.add_item(button)
    async def open_modal(self, interaction: discord.Interaction):
        panel = panels.get(self.panel_id)
        if not panel:
            return await interaction.response.send_message(
                "❌ ฟอร์มนี้ถูกลบไปแล้ว", ephemeral=True
            )
        await interaction.response.send_modal(
            ApplicationModal(self.panel_id, panel["questions"])
        )
class ApplicationModal(discord.ui.Modal):
    def __init__(self, panel_id: str, questions: list[str]):
        super().__init__(title="ยืนยันตัวตน", timeout=600)
        self.panel_id = panel_id
        self.inputs: list[discord.ui.TextInput] = []
        for index, question in enumerate(questions[:MAX_QUESTIONS]):
            field = discord.ui.TextInput(
                label=(question.strip() or f"คำถามที่ {index + 1}")[:45],
                placeholder="พิมพ์คำตอบของคุณ...",
                style=discord.TextStyle.paragraph,
                required=True,
                max_length=300,
            )
            self.inputs.append(field)
            self.add_item(field)
    async def on_submit(self, interaction: discord.Interaction):
        panel = panels.get(self.panel_id)
        if not panel or not interaction.guild:
            return await interaction.response.send_message(
                "❌ ฟอร์มนี้ไม่พร้อมใช้งานแล้ว", ephemeral=True
            )
        already_pending = any(
            item.get("panel_id") == self.panel_id
            and item.get("guild_id") == interaction.guild.id
            and item.get("user_id") == interaction.user.id
            and item.get("status") == "pending"
            for item in applications.values()
        )
        if already_pending:
            return await interaction.response.send_message(
                "ℹ️ คุณมีใบสมัครที่กำลังรอตรวจสอบอยู่แล้ว", ephemeral=True
            )
        target = interaction.guild.get_channel(
            panel.get("review_channel_id") or interaction.channel.id
        )
        if not target:
            return await interaction.response.send_message(
                "❌ ไม่พบห้องตรวจสอบใบสมัคร", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        submission_id = f"{interaction.user.id}-{int(time.time())}"
        answers = [
            {"question": field.label, "answer": field.value.strip()}
            for field in self.inputs
        ]
        embed = discord.Embed(
            title=f"📋 ใบสมัครจาก {interaction.user.display_name}",
            description="รอการตรวจสอบจากผู้มีสิทธิ์ ⏳",
            color=discord.Color.blurple(),
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        for answer in answers:
            embed.add_field(
                name=f"ℹ️ {answer['question']}",
                value=answer["answer"] or "-",
                inline=False,
            )
        embed.set_footer(text=f"ID: {submission_id}")
        try:
            result = await target.send(
                content=interaction.user.mention,
                embed=embed,
                view=ApplyResultView(self.panel_id, submission_id),
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                "❌ บอทไม่มีสิทธิ์ส่งใบสมัครในห้องตรวจสอบ", ephemeral=True
            )
        applications[submission_id] = {
            "panel_id": self.panel_id,
            "guild_id": interaction.guild.id,
            "channel_id": target.id,
            "message_id": result.id,
            "user_id": interaction.user.id,
            "answers": answers,
            "status": "pending",
        }
        _save(APPLICATIONS_FILE, applications)
        await interaction.followup.send(
            "✅ ส่งใบสมัครแล้ว รอผู้ตรวจสอบอนุมัตินะครับ/คะ", ephemeral=True
        )
class ApplyResultView(discord.ui.View):
    def __init__(self, panel_id: str, application_id: str):
        super().__init__(timeout=None)
        self.panel_id = panel_id
        self.application_id = application_id
        approve = discord.ui.Button(
            label="อนุมัติ", style=discord.ButtonStyle.success,
            emoji="✅", custom_id=f"apply:approve:{application_id}",
        )
        reject = discord.ui.Button(
            label="ปฏิเสธ", style=discord.ButtonStyle.danger,
            emoji="❌", custom_id=f"apply:reject:{application_id}",
        )
        approve.callback = self.approve
        reject.callback = self.reject
        self.add_item(approve)
        self.add_item(reject)
    async def approve(self, interaction: discord.Interaction):
        await self._finish(interaction, True)
    async def reject(self, interaction: discord.Interaction):
        await self._finish(interaction, False)
    async def _finish(self, interaction: discord.Interaction, approved: bool):
        application = applications.get(self.application_id)
        panel = panels.get(self.panel_id)
        if not application or application.get("status") != "pending" or not panel:
            return await interaction.response.send_message(
                "ℹ️ ใบสมัครนี้ถูกดำเนินการไปแล้ว หรือไม่พบข้อมูล", ephemeral=True
            )
        if not interaction.guild or not _can_review(interaction.user, panel):
            return await interaction.response.send_message(
                "❌ คุณไม่มีสิทธิ์ตรวจใบสมัครนี้", ephemeral=True
            )
        applicant = interaction.guild.get_member(application["user_id"])
        role = interaction.guild.get_role(panel.get("role_id"))
        role_note = ""
        if approved:
            if not applicant:
                role_note = "\n⚠️ ไม่พบสมาชิกในเซิร์ฟเวอร์ จึงมอบ role ไม่ได้"
            elif not role:
                role_note = "\n⚠️ ไม่พบ role ที่ตั้งค่าไว้"
            else:
                try:
                    await applicant.add_roles(
                        role, reason=f"ใบสมัครอนุมัติโดย {interaction.user}"
                    )
                    role_note = f"\n🏷️ มอบ role **{role.name}** แล้ว"
                except discord.Forbidden:
                    role_note = "\n⚠️ มอบ role ไม่สำเร็จ ตรวจสอบสิทธิ์ Manage Roles และลำดับ role"
        application["status"] = "approved" if approved else "rejected"
        application["decided_by"] = interaction.user.id
        application["decided_at"] = int(time.time())
        _save(APPLICATIONS_FILE, applications)
        embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed()
        embed.description = (
            f"✅ อนุมัติแล้วโดย {interaction.user.mention}{role_note}"
            if approved
            else f"❌ ปฏิเสธแล้วโดย {interaction.user.mention}"
        )
        embed.color = discord.Color.green() if approved else discord.Color.red()
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(embed=embed, view=self)
        await _log(
            f"{'✅' if approved else '❌'} ใบสมัครถูก{'อนุมัติ' if approved else 'ปฏิเสธ'}\n"
            f"👤 ผู้สมัคร: {applicant.mention if applicant else application['user_id']}\n"
            f"🛡️ ผู้ตรวจ: {interaction.user.mention}"
        )
class PanelSetupModal(discord.ui.Modal, title="🎭 สร้างฟอร์มสมัครรับ role"):
    title_input = discord.ui.TextInput(
        label="หัวข้อฟอร์ม", default="ยืนยันตัวตน", max_length=100
    )
    description_input = discord.ui.TextInput(
        label="คำอธิบาย", default="กรอกข้อมูลเพื่อสมัครรับ role",
        style=discord.TextStyle.paragraph, required=False, max_length=300
    )
    questions_input = discord.ui.TextInput(
        label="คำถาม (บรรทัดละ 1 ข้อ สูงสุด 5 ข้อ)",
        default="ชื่อเล่นอะไร?\nชอบอะไรเป็นพิเศษ?\nแนะนำตัวสั้น ๆ",
        style=discord.TextStyle.paragraph, max_length=500
    )
    button_input = discord.ui.TextInput(
        label="ข้อความบนปุ่ม", default="สมัคร", max_length=80
    )
    def __init__(self, channel, role, approver_role, image_url, review_channel):
        super().__init__()
        self.channel = channel
        self.role = role
        self.approver_role = approver_role
        self.image_url = image_url
        self.review_channel = review_channel
    async def on_submit(self, interaction: discord.Interaction):
        questions = [
            question.strip()
            for question in self.questions_input.value.splitlines()
            if question.strip()
        ][:MAX_QUESTIONS]
        if not questions:
            return await interaction.response.send_message(
                "❌ ต้องมีอย่างน้อย 1 คำถาม", ephemeral=True
            )
        panel_id = f"{interaction.guild.id}-{int(time.time())}"
        panels[panel_id] = {
            "guild_id": interaction.guild.id,
            "channel_id": self.channel.id,
            "role_id": self.role.id,
            "approver_role_id": self.approver_role.id if self.approver_role else None,
            "review_channel_id": self.review_channel.id if self.review_channel else None,
            "questions": questions,
            "button_label": self.button_input.value.strip() or "สมัคร",
        }
        _save(PANELS_FILE, panels)
        embed = discord.Embed(
            title=self.title_input.value.strip() or "ยืนยันตัวตน",
            description=self.description_input.value.strip(),
            color=discord.Color.blurple(),
        )
        if self.image_url:
            embed.set_image(url=self.image_url)
        await self.channel.send(
            embed=embed,
            view=ApplyOpenView(panel_id, panels[panel_id]["button_label"]),
        )
        await interaction.response.send_message(
            f"✅ สร้างฟอร์มที่ {self.channel.mention} แล้ว\n"
            f"🆔 panel id: `{panel_id}`",
            ephemeral=True,
        )
@app_commands.command(
    name="setup_apply",
    description="สร้างฟอร์มสมัครรับ role (เฉพาะแอดมิน/เจ้าของบอท)",
)
@app_commands.describe(
    channel="ห้องที่จะโพสต์ฟอร์ม",
    role="role ที่จะมอบเมื่ออนุมัติ",
    approver_role="role ที่มีสิทธิ์ตรวจใบสมัคร (ไม่บังคับ)",
    review_channel="ห้องตรวจใบสมัคร (ไม่บังคับ)",
    image="รูปภาพประกอบ (ไม่บังคับ)",
)
async def setup_apply(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    role: discord.Role,
    approver_role: discord.Role = None,
    review_channel: discord.TextChannel = None,
    image: discord.Attachment = None,
):
    if not interaction.guild:
        return await interaction.response.send_message(
            "ใช้ได้เฉพาะในเซิร์ฟเวอร์", ephemeral=True
        )
    if not _is_manager(interaction.user):
        return await interaction.response.send_message(
            "❌ เฉพาะแอดมินเซิร์ฟเวอร์หรือเจ้าของบอทเท่านั้น", ephemeral=True
        )
    me = interaction.guild.me
    if not me or not me.guild_permissions.manage_roles or me.top_role <= role:
        return await interaction.response.send_message(
            "❌ บอทไม่มีสิทธิ์ Manage Roles หรือ role นี้อยู่สูงกว่า role ของบอท",
            ephemeral=True,
        )
    if image and not (image.content_type or "").startswith("image/"):
        return await interaction.response.send_message(
            "❌ ไฟล์ที่แนบต้องเป็นรูปภาพ", ephemeral=True
        )
    for target in [channel, review_channel]:
        if target and not target.permissions_for(me).send_messages:
            return await interaction.response.send_message(
                f"❌ บอทส่งข้อความในห้อง {target.mention} ไม่ได้", ephemeral=True
            )
    await interaction.response.send_modal(
        PanelSetupModal(
            channel, role, approver_role, image.url if image else None, review_channel
        )
    )
@app_commands.command(
    name="list_apply",
    description="ดูฟอร์มสมัคร role ในเซิร์ฟเวอร์นี้",
)
async def list_apply(interaction: discord.Interaction):
    if not interaction.guild or not _is_manager(interaction.user):
        return await interaction.response.send_message(
            "❌ เฉพาะแอดมิน/เจ้าของบอทเท่านั้น", ephemeral=True
        )
    rows = []
    for panel_id, panel in panels.items():
        if panel.get("guild_id") != interaction.guild.id:
            continue
        channel = interaction.guild.get_channel(panel.get("channel_id"))
        role = interaction.guild.get_role(panel.get("role_id"))
        rows.append(
            f"`{panel_id}` — {channel.mention if channel else '?'} — "
            f"{role.mention if role else '?'}"
        )
    await interaction.response.send_message(
        "\n".join(rows) if rows else "ℹ️ ยังไม่มีฟอร์มในเซิร์ฟเวอร์นี้",
        ephemeral=True,
    )
@app_commands.command(name="delete_apply", description="ลบฟอร์มสมัคร role")
@app_commands.describe(panel_id="panel id จาก /list_apply")
async def delete_apply(interaction: discord.Interaction, panel_id: str):
    if not interaction.guild or not _is_manager(interaction.user):
        return await interaction.response.send_message(
            "❌ เฉพาะแอดมิน/เจ้าของบอทเท่านั้น", ephemeral=True
        )
    panel = panels.get(panel_id)
    if not panel or panel.get("guild_id") != interaction.guild.id:
        return await interaction.response.send_message(
            "❌ ไม่พบฟอร์มนี้ในเซิร์ฟเวอร์", ephemeral=True
        )
    panels.pop(panel_id)
    _save(PANELS_FILE, panels)
    await interaction.response.send_message(
        f"🗑️ ลบฟอร์ม `{panel_id}` แล้ว ปุ่มเดิมจะใช้งานไม่ได้", ephemeral=True
    )
def setup(
    bot: commands.Bot,
    owner_ids: list[int],
    log_channel_id_getter: Callable[[], int | None],
):
    global _bot, _owner_ids, _log_channel_getter
    _bot = bot
    _owner_ids = set(owner_ids)
    _log_channel_getter = log_channel_id_getter
    bot.tree.add_command(setup_apply)
    bot.tree.add_command(list_apply)
    bot.tree.add_command(delete_apply)
def register_persistent_views(bot: commands.Bot):
    registered_panels = 0
    for panel_id, panel in panels.items():
        try:
            bot.add_view(
                ApplyOpenView(panel_id, panel.get("button_label") or "สมัคร")
            )
            registered_panels += 1
        except (TypeError, ValueError) as exc:
            # One malformed legacy panel must not prevent the remaining
            # application buttons from being restored.
            print(f"apply: restore panel {panel_id} failed: {exc}")
    registered_applications = 0
    for application_id, application in applications.items():
        if application.get("status") == "pending":
            try:
                bot.add_view(
                    ApplyResultView(
                        application["panel_id"],
                        application_id,
                    ),
                    message_id=application.get("message_id"),
                )
                registered_applications += 1
            except (KeyError, TypeError, ValueError) as exc:
                # Keep restoring other pending applications even when an old
                # record is incomplete or contains an invalid message id.
                print(f"apply: restore application {application_id} failed: {exc}")
    print(
        "apply: restored "
        f"{registered_panels} panel view(s) and "
        f"{registered_applications} pending application view(s)"
    )