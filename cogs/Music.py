import asyncio
import os
from typing import cast
from urllib.parse import urlsplit

import discord
from discord import app_commands
from discord.ext import commands
import wavelink

_IDLE_TIMEOUT_SECONDS = 180
_MAX_QUEUE_SIZE = 100
_DEFAULT_VOLUME = 50

_SEARCH_SOURCES: dict[str, wavelink.TrackSource] = {
    "ytmsearch": wavelink.TrackSource.YouTubeMusic,
    "ytm": wavelink.TrackSource.YouTubeMusic,
    "ytsearch": wavelink.TrackSource.YouTube,
    "yt": wavelink.TrackSource.YouTube,
    "scsearch": wavelink.TrackSource.SoundCloud,
    "sc": wavelink.TrackSource.SoundCloud,
}


def _is_http_url(text: str) -> bool:
    try:
        parsed = urlsplit(text)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _format_ms(milliseconds: int | None) -> str:
    if milliseconds is None or milliseconds < 0:
        return "Live / unknown"
    total_seconds = milliseconds // 1000
    minutes, seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _get_requester(track: wavelink.Playable) -> str:
    try:
        requester = track.extras.requester
        if requester:
            return str(requester)
    except AttributeError:
        pass
    return "Unknown"


def _track_link(track: wavelink.Playable) -> str:
    title = _truncate(track.title or "Untitled track", 100)
    if track.uri and _is_http_url(track.uri):
        return f"[{title}]({track.uri})"
    return title


def _resolve_search_source() -> wavelink.TrackSource:
    raw = os.getenv("LAVALINK_SEARCH", "ytmsearch").strip().lower()
    return _SEARCH_SOURCES.get(raw, wavelink.TrackSource.YouTubeMusic)


class Music(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._connect_task: asyncio.Task[None] | None = None
        self._configured = bool(
            os.getenv("LAVALINK_URI", "").strip()
            and os.getenv("LAVALINK_PASSWORD", "").strip()
        )
        self._home_channels: dict[int, int] = {}

    async def cog_load(self) -> None:
        if not self._configured:
            print(
                "[Music] LAVALINK_URI / LAVALINK_PASSWORD not set in .env; "
                "music commands are loaded but inactive until configured."
            )
            return
        self._connect_task = asyncio.create_task(self._connect_node())

    async def cog_unload(self) -> None:
        if self._connect_task is not None and not self._connect_task.done():
            self._connect_task.cancel()
        for guild in list(self.bot.guilds):
            vc = guild.voice_client
            if isinstance(vc, wavelink.Player):
                try:
                    await vc.disconnect()
                except discord.DiscordException:
                    pass
        if wavelink.Pool.nodes:
            await wavelink.Pool.close()
        self._home_channels.clear()

    async def _connect_node(self) -> None:
        uri = os.getenv("LAVALINK_URI", "").strip()
        password = os.getenv("LAVALINK_PASSWORD", "").strip()
        node = wavelink.Node(
            uri=uri,
            password=password,
            inactive_player_timeout=_IDLE_TIMEOUT_SECONDS,
            retries=5,
        )
        try:
            await wavelink.Pool.connect(nodes=[node], client=self.bot)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            print(f"[Music] Failed to connect to Lavalink node ({uri}): {exc}")

    @commands.Cog.listener()
    async def on_wavelink_node_ready(
        self, payload: wavelink.NodeReadyEventPayload
    ) -> None:
        print(f"[Music] Lavalink node connected: {payload.node.identifier}")

    @commands.Cog.listener()
    async def on_wavelink_track_start(
        self, payload: wavelink.TrackStartEventPayload
    ) -> None:
        player = payload.player
        if player is None or player.guild is None:
            return
        channel_id = self._home_channels.get(player.guild.id)
        if channel_id is None:
            return
        channel = player.guild.get_channel(channel_id)
        if not isinstance(
            channel,
            (
                discord.TextChannel,
                discord.Thread,
                discord.VoiceChannel,
                discord.StageChannel,
            ),
        ):
            return
        track = payload.track
        embed = discord.Embed(
            title="Now playing",
            description=_track_link(track),
            color=discord.Colour.green(),
        )
        embed.add_field(
            name="Duration",
            value="Live" if track.is_stream else _format_ms(track.length),
            inline=True,
        )
        if track.author:
            embed.add_field(
                name="Artist", value=_truncate(track.author, 80), inline=True
            )
        embed.set_footer(text=f"Requested by {_get_requester(track)}")
        if track.artwork and _is_http_url(track.artwork):
            embed.set_thumbnail(url=track.artwork)
        try:
            await channel.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player) -> None:
        if player.guild is not None:
            self._home_channels.pop(player.guild.id, None)
        await player.disconnect()

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        guild = member.guild
        me = guild.me
        if me is None:
            return
        if member.id == me.id and before.channel is not None and after.channel is None:
            self._home_channels.pop(guild.id, None)
            return

        vc = guild.voice_client
        if not isinstance(vc, wavelink.Player) or vc.channel is None:
            return
        if before.channel == vc.channel or after.channel == vc.channel:
            humans = [m for m in vc.channel.members if not m.bot]
            if not humans:
                self._home_channels.pop(guild.id, None)
                await vc.disconnect()

    async def _check_node(self, ctx: commands.Context) -> bool:
        if not self._configured:
            await ctx.send(
                "Music is not configured yet. Add `LAVALINK_URI` and "
                "`LAVALINK_PASSWORD` to `.env` and restart the bot.",
                ephemeral=True,
            )
            return False
        connected = [
            node
            for node in wavelink.Pool.nodes.values()
            if node.status is wavelink.NodeStatus.CONNECTED
        ]
        if not connected:
            await ctx.send(
                "The Lavalink music server is currently offline or still connecting. "
                "Check `LAVALINK_URI` / `LAVALINK_PASSWORD` in `.env`.",
                ephemeral=True,
            )
            return False
        return True

    async def _ensure_player(
        self, ctx: commands.Context
    ) -> wavelink.Player | None:
        guild = ctx.guild
        if guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return None

        author_voice = ctx.author.voice
        if author_voice is None or author_voice.channel is None:
            await ctx.send("Join a voice channel first.", ephemeral=True)
            return None

        target_channel = author_voice.channel
        me = guild.me
        if me is not None:
            perms = target_channel.permissions_for(me)
            if not (perms.connect and perms.speak):
                await ctx.send(
                    "I need Connect and Speak permissions in your voice channel.",
                    ephemeral=True,
                )
                return None

        existing = guild.voice_client
        if isinstance(existing, wavelink.Player) and existing.connected:
            if existing.channel != target_channel:
                humans = (
                    [m for m in existing.channel.members if not m.bot]
                    if existing.channel
                    else []
                )
                if humans and (existing.playing or existing.paused):
                    await ctx.send(
                        f"I'm already playing in {existing.channel.mention}. "
                        "Join there to control playback.",
                        ephemeral=True,
                    )
                    return None
                await existing.move_to(target_channel)
            return existing

        try:
            player = await target_channel.connect(
                cls=wavelink.Player, self_deaf=True
            )
            player.autoplay = wavelink.AutoPlayMode.partial
            await player.set_volume(_DEFAULT_VOLUME)
            return cast(wavelink.Player, player)
        except Exception as exc:
            await ctx.send(
                f"Could not join voice channel: `{_truncate(str(exc), 160)}`",
                ephemeral=True,
            )
            return None

    @commands.hybrid_command(
        name="play",
        description="Play a song or add it/a playlist to the queue",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    @app_commands.describe(query="Song name or link (YouTube, SoundCloud, etc.)")
    async def play(self, ctx: commands.Context, *, query: str):
        guild = ctx.guild
        if guild is None:
            await ctx.send("This command can only be used in a server.")
            return

        if not await self._check_node(ctx):
            return

        cleaned = query.strip()
        if not cleaned:
            await ctx.send("Provide a song name or link.", ephemeral=True)
            return

        if (
            not isinstance(ctx.author, discord.Member)
            or ctx.author.voice is None
            or ctx.author.voice.channel is None
        ):
            await ctx.send("Join a voice channel first.", ephemeral=True)
            return

        await ctx.defer()

        player = await self._ensure_player(ctx)
        if player is None:
            return

        remaining_slots = _MAX_QUEUE_SIZE - len(player.queue)
        if remaining_slots <= 0 and (player.playing or player.paused):
            await ctx.send(
                f"The queue is full (max {_MAX_QUEUE_SIZE} tracks).",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        try:
            search_source = None if _is_http_url(cleaned) else _resolve_search_source()
            results = await wavelink.Playable.search(cleaned, source=search_source)
        except Exception as exc:
            await ctx.send(
                f"Search failed for `{_truncate(cleaned, 60)}`: `{_truncate(str(exc), 160)}`",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        if not results:
            await ctx.send(
                f"No results found for `{_truncate(cleaned, 60)}`.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        self._home_channels[guild.id] = ctx.channel.id

        if isinstance(results, wavelink.Playlist):
            tracks = list(results.tracks)[: max(1, remaining_slots)]
            for track in tracks:
                track.extras = {"requester": ctx.author.display_name}
            added = await player.queue.put_wait(tracks)
            embed = discord.Embed(
                title="Playlist added to queue",
                description=(
                    f"Added **{added}** track(s) from "
                    f"**{_truncate(results.name, 100)}**."
                ),
                color=discord.Colour.blurple(),
            )
            if not player.playing and not player.paused:
                await player.play(player.queue.get())
            await ctx.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
            return

        track = results[0]
        track.extras = {"requester": ctx.author.display_name}

        if not player.playing and not player.paused:
            await player.play(track)
            await ctx.send(
                f"Starting **{_truncate(track.title, 80)}**...",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        await player.queue.put_wait(track)
        position = len(player.queue)
        embed = discord.Embed(
            title="Added to queue",
            description=_track_link(track),
            color=discord.Colour.blurple(),
        )
        embed.add_field(name="Position", value=f"#{position}", inline=True)
        embed.add_field(
            name="Duration",
            value="Live" if track.is_stream else _format_ms(track.length),
            inline=True,
        )
        embed.set_footer(text=f"Requested by {ctx.author.display_name}")
        await ctx.send(
            embed=embed, allowed_mentions=discord.AllowedMentions.none()
        )

    @commands.hybrid_command(
        name="pause", description="Pause the currently playing track"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def pause(self, ctx: commands.Context):
        vc = ctx.guild.voice_client if ctx.guild else None
        if not isinstance(vc, wavelink.Player) or not vc.playing or vc.paused:
            await ctx.send("Nothing is actively playing right now.", ephemeral=True)
            return
        await vc.pause(True)
        await ctx.send("Paused playback.")

    @commands.hybrid_command(
        name="resume", description="Resume paused music playback"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def resume(self, ctx: commands.Context):
        vc = ctx.guild.voice_client if ctx.guild else None
        if not isinstance(vc, wavelink.Player) or not vc.paused:
            await ctx.send("Playback is not paused.", ephemeral=True)
            return
        await vc.pause(False)
        await ctx.send("Resumed playback.")

    @commands.hybrid_command(
        name="skip",
        description="Skip the current track and play the next one in queue",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def skip(self, ctx: commands.Context):
        vc = ctx.guild.voice_client if ctx.guild else None
        if not isinstance(vc, wavelink.Player) or not (vc.playing or vc.paused):
            await ctx.send("Nothing is playing right now.", ephemeral=True)
            return
        skipped = await vc.skip(force=True)
        title = skipped.title if skipped is not None else "current track"
        await ctx.send(
            f"Skipped **{_truncate(title, 80)}**.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(
        name="stop",
        description="Stop playback, clear the queue, and leave the voice channel",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def stop(self, ctx: commands.Context):
        guild = ctx.guild
        vc = guild.voice_client if guild else None
        if guild is None or not isinstance(vc, wavelink.Player):
            await ctx.send("I'm not in a voice channel.", ephemeral=True)
            return
        vc.queue.clear()
        self._home_channels.pop(guild.id, None)
        await vc.disconnect()
        await ctx.send("Stopped playback, cleared the queue, and left voice.")

    @commands.hybrid_command(
        name="queue", description="Show the current song queue"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def queue(self, ctx: commands.Context):
        guild = ctx.guild
        vc = guild.voice_client if guild else None
        if (
            guild is None
            or not isinstance(vc, wavelink.Player)
            or (vc.current is None and vc.queue.is_empty)
        ):
            await ctx.send("The queue is empty.")
            return

        embed = discord.Embed(
            title=f"Music queue: {guild.name}",
            color=discord.Colour.blurple(),
        )
        if vc.current is not None:
            dur = "Live" if vc.current.is_stream else _format_ms(vc.current.length)
            embed.add_field(
                name="Now playing",
                value=f"{_track_link(vc.current)} (`{dur}`)",
                inline=False,
            )

        if not vc.queue.is_empty:
            upcoming = list(vc.queue)
            total = len(upcoming)
            lines: list[str] = []
            used = 0
            for idx, track in enumerate(upcoming, start=1):
                dur = "Live" if track.is_stream else _format_ms(track.length)
                line = f"**{idx}.** {_track_link(track)} (`{dur}`)"
                remaining = total - idx
                suffix = f"\n...and {remaining} more track(s)" if remaining > 0 else ""
                addition = (1 if lines else 0) + len(line)
                if used + addition + len(suffix) > 1024:
                    fallback = f"...and {total - idx + 1} more track(s)"
                    if lines and used + 1 + len(fallback) <= 1024:
                        lines.append(fallback)
                    break
                lines.append(line)
                used += addition
            embed.add_field(
                name=f"Up next ({total})",
                value="\n".join(lines),
                inline=False,
            )

        embed.set_footer(text=f"Max queue size: {_MAX_QUEUE_SIZE}")
        await ctx.send(
            embed=embed, allowed_mentions=discord.AllowedMentions.none()
        )

    @commands.hybrid_command(
        name="nowplaying",
        description="Show details about the currently playing track",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def nowplaying(self, ctx: commands.Context):
        vc = ctx.guild.voice_client if ctx.guild else None
        if (
            not isinstance(vc, wavelink.Player)
            or vc.current is None
            or not (vc.playing or vc.paused)
        ):
            await ctx.send("Nothing is playing right now.")
            return

        track = vc.current
        state = "Paused" if vc.paused else "Playing"
        duration_text = (
            "Live"
            if track.is_stream
            else f"{_format_ms(vc.position)} / {_format_ms(track.length)}"
        )
        embed = discord.Embed(
            title=f"Now playing ({state})",
            description=_track_link(track),
            color=discord.Colour.green() if not vc.paused else discord.Colour.orange(),
        )
        embed.add_field(name="Progress", value=duration_text, inline=True)
        if track.author:
            embed.add_field(
                name="Artist", value=_truncate(track.author, 80), inline=True
            )
        embed.set_footer(text=f"Requested by {_get_requester(track)}")
        if track.artwork and _is_http_url(track.artwork):
            embed.set_thumbnail(url=track.artwork)
        await ctx.send(
            embed=embed, allowed_mentions=discord.AllowedMentions.none()
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Music(bot))
