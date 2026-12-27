from collections import Counter
from datetime import datetime, timedelta
import re
from typing import Literal
from urllib.parse import urlsplit

import discord
from discord import app_commands
from discord.ext import commands

_CATCHUP_MAX_SCAN = 300
_CATCHUP_MAX_SECONDS = 7 * 24 * 60 * 60
_DURATION_RE = re.compile(r"^(\d+)\s*([mhd])$", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>()\"']+")
_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_DURATION_UNITS = {"m": 60, "h": 3600, "d": 86400}

_TEXT_PERMS: tuple[tuple[str, str], ...] = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("read_message_history", "Read History"),
    ("attach_files", "Attach Files"),
    ("embed_links", "Embed Links"),
    ("add_reactions", "Add Reactions"),
    ("create_public_threads", "Create Threads"),
    ("send_messages_in_threads", "Send in Threads"),
    ("mention_everyone", "Mention Everyone"),
    ("manage_messages", "Manage Messages"),
    ("manage_channels", "Manage Channel"),
)
_THREAD_PERMS: tuple[tuple[str, str], ...] = (
    ("view_channel", "View Parent"),
    ("send_messages_in_threads", "Send in Threads"),
    ("read_message_history", "Read History"),
    ("attach_files", "Attach Files"),
    ("embed_links", "Embed Links"),
    ("add_reactions", "Add Reactions"),
    ("manage_messages", "Manage Messages"),
    ("manage_threads", "Manage Threads"),
)
_VOICE_PERMS: tuple[tuple[str, str], ...] = (
    ("view_channel", "View Channel"),
    ("connect", "Connect"),
    ("speak", "Speak"),
    ("stream", "Stream / Video"),
    ("mute_members", "Mute Members"),
    ("move_members", "Move Members"),
    ("send_messages", "Text in Voice"),
    ("manage_channels", "Manage Channel"),
)
_RISKY_PERMS: tuple[tuple[str, str], ...] = (
    ("manage_guild", "Manage Server"),
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("manage_webhooks", "Manage Webhooks"),
    ("ban_members", "Ban Members"),
    ("kick_members", "Kick Members"),
    ("mention_everyone", "Mention Everyone"),
    ("manage_messages", "Manage Messages"),
)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _join_within_limit(lines: list[str], limit: int = 1024, noun: str = "more") -> str:
    if not lines:
        return "None"

    kept: list[str] = []
    used = 0
    total = len(lines)

    for idx, line in enumerate(lines):
        remaining = total - idx - 1
        suffix = f"\n...and {remaining} {noun}" if remaining > 0 else ""
        addition = (1 if kept else 0) + len(line)
        if used + addition + len(suffix) > limit:
            unshown = total - idx
            fallback = f"...and {unshown} {noun}"
            if not kept:
                return _truncate(line, limit)
            if used + 1 + len(fallback) <= limit:
                kept.append(fallback)
            break
        kept.append(line)
        used += addition

    return "\n".join(kept)


def _clean_preview(text: str, limit: int = 80) -> str:
    collapsed = " ".join(text.split())
    collapsed = collapsed.replace("`", "'")
    return _truncate(collapsed, limit)


def _parse_catchup_window(raw: str) -> tuple[str, int] | None:
    value = raw.strip()
    if value.isdigit():
        count = int(value)
        if 10 <= count <= _CATCHUP_MAX_SCAN:
            return ("count", count)
        return None

    match = _DURATION_RE.match(value)
    if not match:
        return None

    amount = int(match.group(1))
    unit = match.group(2).lower()
    seconds = amount * _DURATION_UNITS[unit]
    if 60 <= seconds <= _CATCHUP_MAX_SECONDS:
        return ("time", seconds)
    return None


def _explain_permission(
    guild: discord.Guild,
    member: discord.Member,
    channel: discord.abc.GuildChannel,
    perm_channel: discord.abc.GuildChannel,
    actual_perms: discord.Permissions,
    perm_name: str,
) -> tuple[bool, str]:
    actual_allowed = bool(getattr(actual_perms, perm_name))

    if member.id == guild.owner_id:
        return actual_allowed, "Server owner"

    for role in reversed(member.roles):
        if role.permissions.administrator:
            return actual_allowed, f"Admin via {role.mention}"

    # Determine raw (pre-implicit-rule) permission state and its winning source.
    member_ow = perm_channel.overwrites.get(member)
    member_val = getattr(member_ow, perm_name) if member_ow is not None else None
    if member_val is not None:
        raw_allowed = bool(member_val)
        reason = "Member overwrite (allow)" if raw_allowed else "Member overwrite (deny)"
    else:
        allow_roles: list[discord.Role] = []
        deny_roles: list[discord.Role] = []
        for role in reversed(member.roles):
            if role == guild.default_role:
                continue
            ow = perm_channel.overwrites.get(role)
            if ow is None:
                continue
            val = getattr(ow, perm_name)
            if val is True:
                allow_roles.append(role)
            elif val is False:
                deny_roles.append(role)

        if allow_roles:
            raw_allowed = True
            names = ", ".join(r.mention for r in allow_roles[:2])
            reason = f"Channel allow: {names}"
        elif deny_roles:
            raw_allowed = False
            names = ", ".join(r.mention for r in deny_roles[:2])
            reason = f"Channel deny: {names}"
        else:
            everyone_ow = perm_channel.overwrites.get(guild.default_role)
            everyone_val = (
                getattr(everyone_ow, perm_name) if everyone_ow is not None else None
            )
            if everyone_val is not None:
                raw_allowed = bool(everyone_val)
                reason = (
                    "Channel allow: @everyone"
                    if raw_allowed
                    else "Channel deny: @everyone"
                )
            else:
                base_roles = [
                    r
                    for r in reversed(member.roles)
                    if r != guild.default_role and getattr(r.permissions, perm_name)
                ]
                if base_roles:
                    raw_allowed = True
                    names = ", ".join(r.mention for r in base_roles[:2])
                    reason = f"Role: {names}"
                elif getattr(guild.default_role.permissions, perm_name):
                    raw_allowed = True
                    reason = "Base: @everyone"
                else:
                    raw_allowed = False
                    reason = "Not granted by any role"

    if raw_allowed != actual_allowed and not actual_allowed:
        if member.is_timed_out() and member.timed_out_until is not None:
            return (
                False,
                f"Timed out until <t:{int(member.timed_out_until.timestamp())}:R>",
            )
        if perm_name != "view_channel" and not actual_perms.view_channel:
            return False, "Blocked (no View Channel)"
        if (
            isinstance(channel, discord.Thread)
            and channel.locked
            and not actual_perms.manage_threads
        ):
            return False, "Thread is locked"
        if (
            isinstance(channel, (discord.VoiceChannel, discord.StageChannel))
            and perm_name in {"speak", "stream"}
            and not actual_perms.connect
        ):
            return False, "Blocked (no Connect)"
        if (
            perm_name
            in {
                "attach_files",
                "embed_links",
                "add_reactions",
                "mention_everyone",
                "create_public_threads",
                "send_messages_in_threads",
            }
            and not actual_perms.send_messages
        ):
            return False, "Blocked (no Send Messages)"
        return False, "Overridden by Discord rules"

    return actual_allowed, reason


class Utilities(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="ping", description="Show the bot's response latency")
    async def ping(self, ctx: commands.Context):
        latency_ms = round(self.bot.latency * 1000)
        await ctx.send(f"Pong! WebSocket latency: **{latency_ms} ms**")

    @commands.hybrid_command(
        name="userinfo", description="Show information about a server member"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def userinfo(
        self, ctx: commands.Context, member: discord.Member | None = None
    ):
        target = member or ctx.author
        if not isinstance(target, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return

        embed = discord.Embed(
            title=f"User information: {target}",
            color=discord.Colour.blurple(),
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="User ID", value=target.id, inline=True)
        embed.add_field(
            name="Account created",
            value=f"<t:{int(target.created_at.timestamp())}:F>",
            inline=False,
        )

        if target.joined_at is not None:
            embed.add_field(
                name="Joined server",
                value=f"<t:{int(target.joined_at.timestamp())}:F>",
                inline=False,
            )

        embed.add_field(name="Top role", value=target.top_role.mention, inline=True)
        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="serverinfo", description="Show information about this server"
    )
    async def serverinfo(self, ctx: commands.Context):
        guild = ctx.guild
        if guild is None:
            await ctx.send("This command can only be used in a server.")
            return

        embed = discord.Embed(
            title=guild.name,
            color=discord.Colour.blurple(),
        )
        if guild.icon is not None:
            embed.set_thumbnail(url=guild.icon.url)

        embed.add_field(name="Server ID", value=guild.id, inline=True)
        embed.add_field(name="Owner", value=f"<@{guild.owner_id}>", inline=True)
        embed.add_field(
            name="Members", value=guild.member_count or "Unknown", inline=True
        )
        embed.add_field(
            name="Created",
            value=f"<t:{int(guild.created_at.timestamp())}:F>",
            inline=False,
        )
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="avatar", description="Show a member's profile picture")
    async def avatar(
        self, ctx: commands.Context, member: discord.Member | None = None
    ):
        target = member or ctx.author
        avatar_url = target.display_avatar.url
        embed = discord.Embed(
            title=f"{target.display_name}'s avatar",
            color=discord.Colour.blurple(),
        )
        embed.set_image(url=avatar_url)
        embed.add_field(name="Open image", value=f"[Click here]({avatar_url})")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="embed", description="Create a custom embed")
    @app_commands.describe(
        title="Embed title",
        description="Embed description",
        color_hex="Six-digit hex color, with or without #",
        footer="Optional footer text",
        image_url="Optional image URL",
        thumbnail_url="Optional thumbnail URL",
    )
    async def custom_embed(
        self,
        ctx: commands.Context,
        title: str,
        description: str,
        color_hex: str = "5865F2",
        footer: str | None = None,
        image_url: str | None = None,
        thumbnail_url: str | None = None,
    ):
        if not title.strip() or len(title) > 256:
            await ctx.send("The title must contain 1 to 256 characters.")
            return
        if not description.strip() or len(description) > 4096:
            await ctx.send("The description must contain 1 to 4096 characters.")
            return
        if footer is not None and len(footer) > 2048:
            await ctx.send("The footer cannot exceed 2048 characters.")
            return
        if len(title) + len(description) + len(footer or "") > 6000:
            await ctx.send("The combined embed text cannot exceed 6000 characters.")
            return

        normalized_color = color_hex.strip().removeprefix("#")
        try:
            color = discord.Colour(int(normalized_color, 16))
        except ValueError:
            await ctx.send("Use a six-digit hex color, such as `#5865F2`.")
            return
        if len(normalized_color) != 6:
            await ctx.send("Use a six-digit hex color, such as `#5865F2`.")
            return

        for label, image in (
            ("Image URL", image_url),
            ("Thumbnail URL", thumbnail_url),
        ):
            if image is not None:
                try:
                    parsed_url = urlsplit(image)
                except ValueError:
                    await ctx.send(f"{label} must be a valid HTTP or HTTPS URL.")
                    return
                if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                    await ctx.send(f"{label} must be a valid HTTP or HTTPS URL.")
                    return

        embed = discord.Embed(title=title, description=description, color=color)
        if footer:
            embed.set_footer(text=footer)
        if image_url:
            embed.set_image(url=image_url)
        if thumbnail_url:
            embed.set_thumbnail(url=thumbnail_url)

        await ctx.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(
        name="catchup",
        description="Digest missed messages: highlights, open questions, links, and top speakers",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    @app_commands.describe(
        window="Time window (e.g. 30m, 6h, 1d up to 7d) or message count (10-300)"
    )
    async def catchup(self, ctx: commands.Context, window: str = "6h"):
        guild = ctx.guild
        channel = ctx.channel
        if guild is None or not isinstance(
            channel,
            (
                discord.TextChannel,
                discord.Thread,
                discord.VoiceChannel,
                discord.StageChannel,
            ),
        ):
            await ctx.send("Use this command inside a server text channel or thread.")
            return

        parsed = _parse_catchup_window(window)
        if parsed is None:
            await ctx.send(
                "Use a message count like `100` (10–300) or a duration like `30m`, `6h`, or `1d` (1m–7d).",
                ephemeral=True,
            )
            return

        caller_perms = channel.permissions_for(ctx.author)
        if not (caller_perms.view_channel and caller_perms.read_message_history):
            await ctx.send(
                "You need View Channel and Read Message History permissions here.",
                ephemeral=True,
            )
            return

        me = guild.me
        if me is None:
            await ctx.send("Could not verify bot permissions.", ephemeral=True)
            return
        bot_perms = channel.permissions_for(me)
        if not (bot_perms.view_channel and bot_perms.read_message_history):
            await ctx.send(
                "I need View Channel and Read Message History permissions in this channel.",
                ephemeral=True,
            )
            return

        await ctx.defer(ephemeral=True)

        mode, value = parsed
        after_dt = (
            discord.utils.utcnow() - timedelta(seconds=value)
            if mode == "time"
            else None
        )
        scan_limit = value if mode == "count" else _CATCHUP_MAX_SCAN

        scanned: list[discord.Message] = []
        try:
            async for msg in channel.history(limit=scan_limit, oldest_first=False):
                if after_dt is not None and msg.created_at < after_dt:
                    break
                scanned.append(msg)
        except discord.Forbidden:
            await ctx.send(
                "I don't have permission to read message history here.",
                ephemeral=True,
            )
            return

        scanned.reverse()
        capped = mode == "time" and len(scanned) == _CATCHUP_MAX_SCAN

        human_messages = [
            msg
            for msg in scanned
            if not msg.author.bot
            and (msg.content.strip() or msg.attachments)
        ]
        if not human_messages:
            await ctx.send(
                f"No recent human messages found in `{window}`.",
                ephemeral=True,
            )
            return

        speakers = Counter(msg.author.display_name for msg in human_messages)
        replied_to_ids = {
            msg.reference.message_id
            for msg in human_messages
            if msg.reference and msg.reference.message_id is not None
        }

        highlights: list[tuple[int, discord.Message]] = []
        questions: list[discord.Message] = []
        links: list[str] = []
        seen_links: set[str] = set()

        for msg in human_messages:
            react_total = sum(r.count for r in msg.reactions)
            if react_total > 0:
                highlights.append((react_total, msg))

            if msg.content:
                cleaned = _CODE_BLOCK_RE.sub(" ", msg.content)
                cleaned = _INLINE_CODE_RE.sub(" ", cleaned)
                for raw_url in _URL_RE.findall(cleaned):
                    url = raw_url.rstrip(".,;:!?)]}")
                    if url not in seen_links:
                        seen_links.add(url)
                        links.append(url)

                no_urls = _URL_RE.sub(" ", cleaned).strip()
                stripped_q = no_urls.rstrip(" \t\n\"')]*_~")
                if (
                    len(stripped_q) >= 8
                    and stripped_q.endswith("?")
                    and msg.id not in replied_to_ids
                ):
                    questions.append(msg)

        highlights.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)
        earliest = human_messages[0]
        latest = human_messages[-1]

        cap_note = f" (capped at latest {_CATCHUP_MAX_SCAN})" if capped else ""
        embed = discord.Embed(
            title=f"Catch-up: #{channel.name}",
            description=(
                f"**{len(human_messages)}** messages from **{len(speakers)}** speakers{cap_note}\n"
                f"<t:{int(earliest.created_at.timestamp())}:R> → "
                f"<t:{int(latest.created_at.timestamp())}:R> · "
                f"[Jump to start]({earliest.jump_url})"
            ),
            color=discord.Colour.blurple(),
        )

        speaker_lines = [
            f"• **{name}** — {count} ({round(count * 100 / len(human_messages))}%)"
            for name, count in speakers.most_common(5)
        ]
        embed.add_field(
            name="Top speakers",
            value=_join_within_limit(speaker_lines),
            inline=False,
        )

        if highlights:
            highlight_lines = [
                f"• **{count} reacts** — {msg.author.display_name}: "
                f"{_clean_preview(msg.content or '[attachment]', 70)} "
                f"([jump]({msg.jump_url}))"
                for count, msg in highlights[:4]
            ]
            embed.add_field(
                name="Most reacted",
                value=_join_within_limit(highlight_lines),
                inline=False,
            )

        if questions:
            question_lines = [
                f"• {msg.author.display_name}: "
                f"{_clean_preview(msg.content, 85)} ([jump]({msg.jump_url}))"
                for msg in questions[-5:]
            ]
            embed.add_field(
                name="Unreplied questions",
                value=_join_within_limit(question_lines),
                inline=False,
            )

        if links:
            link_lines = [
                f"• [{urlsplit(url).netloc.removeprefix('www.') or 'link'}]({url})"
                for url in links[:6]
            ]
            if len(links) > 6:
                extra = f"\n...and {len(links) - 6} more links"
                link_value = (
                    _join_within_limit(
                        link_lines, limit=1024 - len(extra), noun="more links"
                    )
                    + extra
                )
            else:
                link_value = _join_within_limit(link_lines, noun="more links")
            embed.add_field(
                name="Shared links",
                value=link_value,
                inline=False,
            )

        embed.set_footer(text=f"Window: {window} · Bot messages skipped")
        await ctx.send(
            embed=embed,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(
        name="perms",
        description="Explain why a member can or cannot do actions in a channel",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    @app_commands.describe(
        member="Member to inspect (defaults to you)",
        channel="Channel or thread to inspect (defaults to current)",
    )
    async def perms(
        self,
        ctx: commands.Context,
        member: discord.Member | None = None,
        channel: (
            discord.TextChannel
            | discord.VoiceChannel
            | discord.StageChannel
            | discord.ForumChannel
            | discord.Thread
            | None
        ) = None,
    ):
        guild = ctx.guild
        target_member = member or ctx.author
        target_channel = channel or ctx.channel
        if guild is None or not isinstance(target_member, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return
        if not isinstance(
            target_channel,
            (
                discord.TextChannel,
                discord.VoiceChannel,
                discord.StageChannel,
                discord.ForumChannel,
                discord.Thread,
            ),
        ):
            await ctx.send("Choose a text, voice, stage, forum channel, or thread.")
            return

        if not target_channel.permissions_for(ctx.author).view_channel:
            await ctx.send(
                "You don't have permission to view that channel.",
                ephemeral=True,
            )
            return

        if isinstance(target_channel, discord.Thread):
            perm_channel = target_channel.parent
            if perm_channel is None:
                await ctx.send(
                    "Could not resolve this thread's parent channel.",
                    ephemeral=True,
                )
                return
            checks = _THREAD_PERMS
            note = f"Overwrites inherited from {perm_channel.mention}."
        elif isinstance(target_channel, (discord.VoiceChannel, discord.StageChannel)):
            perm_channel = target_channel
            checks = _VOICE_PERMS
            note = "Checked against effective server and channel overwrites."
        else:
            perm_channel = target_channel
            checks = _TEXT_PERMS
            note = "Checked against effective server and channel overwrites."

        actual_perms = target_channel.permissions_for(target_member)
        lines: list[str] = []
        for perm_name, label in checks:
            allowed, reason = _explain_permission(
                guild, target_member, target_channel, perm_channel, actual_perms, perm_name
            )
            icon = "✅" if allowed else "❌"
            lines.append(f"{icon} **{label}** — {reason}")

        embed = discord.Embed(
            title=f"Permissions: {target_member.display_name} in #{target_channel.name}",
            description=note,
            color=discord.Colour.blurple(),
        )
        embed.add_field(
            name="Effective permissions & reason",
            value=_join_within_limit(lines),
            inline=False,
        )
        if target_member.is_timed_out() and target_member.timed_out_until is not None:
            embed.add_field(
                name="Active timeout",
                value=f"Expires <t:{int(target_member.timed_out_until.timestamp())}:R>",
                inline=False,
            )
        embed.set_footer(text=f"Top role: {target_member.top_role.name}")

        await ctx.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(
        name="overlap",
        description="Find members shared between or unique to two roles",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    @app_commands.describe(
        role_a="First role",
        role_b="Second role",
        mode="Which set of members to list",
    )
    async def overlap(
        self,
        ctx: commands.Context,
        role_a: discord.Role,
        role_b: discord.Role,
        mode: Literal["both", "only_first", "only_second", "either"] = "both",
    ):
        guild = ctx.guild
        if guild is None:
            await ctx.send("This command can only be used in a server.")
            return

        set_a = set(role_a.members)
        set_b = set(role_b.members)
        both = set_a & set_b
        only_a = set_a - set_b
        only_b = set_b - set_a
        either = set_a | set_b

        mode_map = {
            "both": (both, f"In both {role_a.mention} and {role_b.mention}"),
            "only_first": (only_a, f"Only in {role_a.mention} (not {role_b.mention})"),
            "only_second": (only_b, f"Only in {role_b.mention} (not {role_a.mention})"),
            "either": (either, f"In either {role_a.mention} or {role_b.mention}"),
        }
        matched, label = mode_map[mode]
        jaccard = round((len(both) / len(either)) * 100) if either else 0

        statuses = Counter(m.status for m in matched)
        active = (
            statuses[discord.Status.online]
            + statuses[discord.Status.idle]
            + statuses[discord.Status.dnd]
        )

        sorted_members = sorted(matched, key=lambda m: m.display_name.lower())
        member_lines = [m.mention for m in sorted_members]

        embed = discord.Embed(
            title="Role overlap",
            description=f"{label}\nMatched **{len(matched)}** members (**{active}** active right now).",
            color=discord.Colour.blurple(),
        )
        embed.add_field(name="Both", value=str(len(both)), inline=True)
        embed.add_field(name=f"Only {role_a.name}", value=str(len(only_a)), inline=True)
        embed.add_field(name=f"Only {role_b.name}", value=str(len(only_b)), inline=True)
        embed.add_field(
            name=f"Members ({len(matched)})",
            value=_join_within_limit(member_lines, noun="more members"),
            inline=False,
        )
        embed.set_footer(
            text=f"{role_a.name}: {len(set_a)} · {role_b.name}: {len(set_b)} · Similarity: {jaccard}%"
        )

        await ctx.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(
        name="stale",
        description="Find inactive or never-used text channels using last message timestamps",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    @app_commands.describe(
        days="Minimum days since last message (0 lists all channels oldest-first)"
    )
    async def stale(self, ctx: commands.Context, days: int = 30):
        guild = ctx.guild
        if guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return
        if not (
            ctx.author.id == guild.owner_id
            or ctx.author.guild_permissions.administrator
            or ctx.author.guild_permissions.manage_channels
        ):
            await ctx.send(
                "You need the Manage Channels permission to run this command.",
                ephemeral=True,
            )
            return
        if not 0 <= days <= 3650:
            await ctx.send("Days must be between `0` and `3650`.", ephemeral=True)
            return

        now = discord.utils.utcnow()
        quiet: list[tuple[datetime, discord.TextChannel]] = []
        never_used: list[discord.TextChannel] = []

        for ch in guild.text_channels:
            if ch.last_message_id is None:
                never_used.append(ch)
                continue
            last_dt = discord.utils.snowflake_time(ch.last_message_id)
            age_days = (now - last_dt).total_seconds() / 86400
            if age_days >= days:
                quiet.append((last_dt, ch))

        quiet.sort(key=lambda item: item[0])
        never_used.sort(key=lambda ch: ch.created_at)

        if not quiet and not never_used:
            await ctx.send(
                f"No text channels have been inactive for **{days}+ days**.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"Stale text channels ({days}+ days)"
            if days > 0
            else "Text channels (oldest activity first)",
            description=(
                f"Found **{len(quiet)}** quiet and **{len(never_used)}** never-used "
                f"out of **{len(guild.text_channels)}** text channels."
            ),
            color=discord.Colour.orange(),
        )

        if quiet:
            quiet_lines = [
                f"• {ch.mention}"
                f"{f' ({ch.category.name})' if ch.category else ''} — "
                f"<t:{int(last_dt.timestamp())}:R>"
                for last_dt, ch in quiet
            ]
            embed.add_field(
                name=f"Quiet channels ({len(quiet)})",
                value=_join_within_limit(quiet_lines, noun="more channels"),
                inline=False,
            )

        if never_used:
            unused_lines = [
                f"• {ch.mention}"
                f"{f' ({ch.category.name})' if ch.category else ''} — "
                f"created <t:{int(ch.created_at.timestamp())}:R>"
                for ch in never_used
            ]
            embed.add_field(
                name=f"Never used ({len(never_used)})",
                value=_join_within_limit(unused_lines, noun="more channels"),
                inline=False,
            )

        embed.set_footer(text="Based on each channel's last message ID (no history scan).")
        await ctx.send(
            embed=embed,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(
        name="roleaudit",
        description="Audit roles for risky permissions, hierarchy blocks, and unused roles",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def roleaudit(self, ctx: commands.Context):
        guild = ctx.guild
        if guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return
        if not (
            ctx.author.id == guild.owner_id
            or ctx.author.guild_permissions.administrator
            or ctx.author.guild_permissions.manage_roles
        ):
            await ctx.send(
                "You need the Manage Roles permission to run this command.",
                ephemeral=True,
            )
            return

        bot_top = guild.me.top_role if guild.me is not None else None
        risky_lines: list[str] = []
        above_bot_lines: list[str] = []
        empty_lines: list[str] = []

        for role in reversed(guild.roles):
            perms = role.permissions
            prefix = "⚠️ " if role == guild.default_role else "• "
            if perms.administrator:
                risky_lines.append(
                    f"{prefix}{role.mention} ({len(role.members)}) — **Administrator**"
                )
            else:
                flagged = [
                    label for attr, label in _RISKY_PERMS if getattr(perms, attr)
                ]
                if flagged:
                    risky_lines.append(
                        f"{prefix}{role.mention} ({len(role.members)}) — "
                        f"{', '.join(flagged[:4])}"
                        f"{f' +{len(flagged) - 4}' if len(flagged) > 4 else ''}"
                    )

            if role == guild.default_role:
                continue

            if bot_top is not None and role.position >= bot_top.position:
                above_bot_lines.append(f"• {role.mention} ({len(role.members)})")

            if not role.managed and len(role.members) == 0:
                empty_lines.append(f"• {role.mention}")

        embed = discord.Embed(
            title=f"Role audit: {guild.name}",
            description=f"Scanned **{len(guild.roles)}** roles (including `@everyone`).",
            color=discord.Colour.gold() if (risky_lines or empty_lines) else discord.Colour.green(),
        )
        embed.add_field(
            name=f"High-impact permissions ({len(risky_lines)})",
            value=_join_within_limit(risky_lines, noun="more roles"),
            inline=False,
        )
        embed.add_field(
            name=f"Empty non-managed roles ({len(empty_lines)})",
            value=_join_within_limit(empty_lines, noun="more roles"),
            inline=False,
        )
        if above_bot_lines:
            embed.add_field(
                name=f"At or above bot's role ({len(above_bot_lines)})",
                value=_join_within_limit(above_bot_lines, noun="more roles"),
                inline=False,
            )

        embed.set_footer(
            text=(
                f"Risky: {len(risky_lines)} · Empty: {len(empty_lines)} · "
                f"Unmanageable: {len(above_bot_lines)}"
            )
        )
        await ctx.send(
            embed=embed,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(
        name="prefix",
        description="View or change the bot's command prefix for this server (admin only)",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    @app_commands.describe(
        new_prefix="New prefix (1-5 characters, no spaces, cannot start with /)"
    )
    async def prefix(self, ctx: commands.Context, new_prefix: str | None = None):
        guild = ctx.guild
        if guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return

        current = self.bot.get_guild_prefix(guild.id)
        if new_prefix is None:
            await ctx.send(
                f"Current prefix for **{guild.name}**: `{current}` "
                f"(you can also mention me or use `/` commands).",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        if not (
            ctx.author.id == guild.owner_id
            or ctx.author.guild_permissions.administrator
        ):
            await ctx.send(
                "Only server administrators can change the bot prefix.",
                ephemeral=True,
            )
            return

        normalized = new_prefix.strip()
        if not 1 <= len(normalized) <= 5:
            await ctx.send(
                "Prefix must be between `1` and `5` characters.",
                ephemeral=True,
            )
            return
        if any(ch.isspace() for ch in normalized):
            await ctx.send(
                "Prefix cannot contain spaces.",
                ephemeral=True,
            )
            return
        if normalized.startswith("/"):
            await ctx.send(
                "Prefix cannot start with `/` (reserved for slash commands).",
                ephemeral=True,
            )
            return
        if "`" in normalized:
            await ctx.send(
                "Prefix cannot contain backticks.",
                ephemeral=True,
            )
            return

        try:
            self.bot.set_guild_prefix(guild.id, normalized)
        except OSError as exc:
            print(f"[Utilities] Failed to save prefix for guild {guild.id}: {exc}")
            await ctx.send(
                "Couldn't save the new prefix right now. Please try again later.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        await ctx.send(
            f"Prefix updated from `{current}` to `{normalized}`.\n"
            f"Example: `{normalized}ping` (or `/ping`).",
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Utilities(bot))