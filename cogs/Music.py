import asyncio
from collections import deque
import os
import random
import time
from typing import cast
from urllib.parse import urlsplit

import discord
from discord import app_commands
from discord.ext import commands
import wavelink

_IDLE_TIMEOUT_SECONDS = 180
_MAX_QUEUE_SIZE = 100
_DEFAULT_VOLUME = 50
_MIN_VOLUME = 0
_MAX_VOLUME = 150
_VOLUME_STEP = 10
_RECOMMENDED_COUNT = 5
_RECENT_HISTORY_LIMIT = 25
_MAX_AUTO_ERRORS = 3

_SEARCH_SOURCES: dict[str, wavelink.TrackSource | str] = {
    "jssearch": "jssearch",
    "js": "jssearch",
    "jiosaavn": "jssearch",
    "scsearch": wavelink.TrackSource.SoundCloud,
    "sc": wavelink.TrackSource.SoundCloud,
    "ytmsearch": wavelink.TrackSource.YouTubeMusic,
    "ytm": wavelink.TrackSource.YouTubeMusic,
    "ytsearch": wavelink.TrackSource.YouTube,
    "yt": wavelink.TrackSource.YouTube,
    "dzsearch": "dzsearch",
    "dz": "dzsearch",
}

_LOOP_LABELS: dict[wavelink.QueueMode, str] = {
    wavelink.QueueMode.normal: "Off",
    wavelink.QueueMode.loop: "Track",
    wavelink.QueueMode.loop_all: "Queue",
}

_LOOP_CYCLE: dict[wavelink.QueueMode, wavelink.QueueMode] = {
    wavelink.QueueMode.normal: wavelink.QueueMode.loop,
    wavelink.QueueMode.loop: wavelink.QueueMode.loop_all,
    wavelink.QueueMode.loop_all: wavelink.QueueMode.normal,
}

_MessageableChannel = (
    discord.TextChannel
    | discord.Thread
    | discord.VoiceChannel
    | discord.StageChannel
)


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


def _progress_bar(position_ms: int, length_ms: int, segments: int = 12) -> str:
    if length_ms <= 0:
        return "🔴 LIVE"
    ratio = min(1.0, max(0.0, position_ms / length_ms))
    index = min(segments - 1, int(ratio * segments))
    bar = "─" * index + "●" + "─" * (segments - index - 1)
    return f"`{bar}` `{_format_ms(position_ms)} / {_format_ms(length_ms)}`"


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


def _resolve_search_source() -> wavelink.TrackSource | str:
    raw = os.getenv("LAVALINK_SEARCH", "jssearch").strip().lower()
    return _SEARCH_SOURCES.get(raw, "jssearch")


def _search_source_order() -> list[wavelink.TrackSource | str]:
    preferred = _resolve_search_source()
    order: list[wavelink.TrackSource | str] = [preferred]
    for source in (
        "jssearch",
        wavelink.TrackSource.SoundCloud,
        wavelink.TrackSource.YouTubeMusic,
        wavelink.TrackSource.YouTube,
    ):
        if source not in order:
            order.append(source)
    return order


def _load_node_configs() -> list[tuple[str, str, str]]:
    configs: list[tuple[str, str, str]] = []
    seen_uris: set[str] = set()

    def _add(label: str, uri_key: str, pw_key: str) -> None:
        uri = os.getenv(uri_key, "").strip().rstrip("/")
        password = os.getenv(pw_key, "").strip()
        if not uri or not password or uri in seen_uris:
            return
        seen_uris.add(uri)
        configs.append((label, uri, password))

    _add("node_1", "LAVALINK_URI", "LAVALINK_PASSWORD")
    for idx in range(2, 11):
        _add(f"node_{idx}", f"LAVALINK_URI_{idx}", f"LAVALINK_PASSWORD_{idx}")
    return configs


def _app_emoji(
    bot: commands.Bot, name: str, fallback: str
) -> discord.Emoji | str:
    se = getattr(bot, "se", None)
    if isinstance(se, dict):
        emoji = se.get(name)
        if emoji is not None:
            return emoji
    return fallback


def _is_same_track(a: wavelink.Playable | None, b: wavelink.Playable | None) -> bool:
    if a is None or b is None:
        return False
    if a is b:
        return True
    if getattr(a, "encoded", None) and a.encoded == getattr(b, "encoded", None):
        return True
    return bool(getattr(a, "uri", None) and a.uri == getattr(b, "uri", None))


def _track_key(track: wavelink.Playable) -> str:
    identifier = getattr(track, "identifier", None)
    source = getattr(track, "source", None)
    if identifier and source:
        return f"{source}:{identifier}"
    if identifier:
        return str(identifier)
    uri = getattr(track, "uri", None)
    if uri:
        return str(uri)
    return f"{getattr(track, 'title', '')}:{getattr(track, 'author', '')}".lower()


def _has_previous_track(player: wavelink.Player | None) -> bool:
    if not isinstance(player, wavelink.Player) or player.queue.history is None:
        return False
    history = player.queue.history
    if len(history) == 0:
        return False
    if len(history) == 1 and _is_same_track(history[-1], player.current):
        return False
    return True


def _pop_previous_track(player: wavelink.Player) -> wavelink.Playable | None:
    history = player.queue.history
    if history is None or len(history) == 0:
        return None
    if _is_same_track(history[-1], player.current):
        if len(history) < 2:
            return None
        history.get_at(len(history) - 1)
    return history.get_at(len(history) - 1)


def _format_queue_lines(
    tracks: list[wavelink.Playable],
    *,
    limit: int = 1024,
    max_items: int | None = None,
) -> str:
    if not tracks:
        return "Queue is empty."
    total = len(tracks)
    shown = tracks[:max_items] if max_items is not None else tracks
    lines: list[str] = []
    used = 0
    for idx, track in enumerate(shown, start=1):
        dur = "Live" if track.is_stream else _format_ms(track.length)
        line = f"**{idx}.** {_track_link(track)} (`{dur}`)"
        remaining = total - idx
        suffix = f"\n...and {remaining} more track(s)" if remaining > 0 else ""
        addition = (1 if lines else 0) + len(line)
        if used + addition + len(suffix) > limit:
            fallback = f"...and {total - idx + 1} more track(s)"
            if lines and used + 1 + len(fallback) <= limit:
                lines.append(fallback)
            break
        lines.append(line)
        used += addition
    else:
        remaining = total - len(shown)
        if remaining > 0:
            fallback = f"...and {remaining} more track(s)"
            if used + 1 + len(fallback) <= limit:
                lines.append(fallback)
    return "\n".join(lines)


class AddSongModal(discord.ui.Modal, title="Add song to queue"):
    query = discord.ui.TextInput(
        label="Song name or URL",
        placeholder="e.g. End of the World or a YouTube / SoundCloud link",
        min_length=1,
        max_length=250,
    )

    def __init__(self, cog: "Music", guild_id: int):
        super().__init__()
        self.cog = cog
        self.guild_id = guild_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This dashboard can only be used in a server.", ephemeral=True
            )
            return

        if not self.cog._is_node_ready():
            await interaction.response.send_message(
                self.cog._node_error_message(), ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        player, err = await self.cog._ensure_player_for_member(
            guild, interaction.user
        )
        if player is None:
            await interaction.followup.send(err or "Could not join voice.", ephemeral=True)
            return

        message, embed = await self.cog._search_and_enqueue(
            guild=guild,
            player=player,
            query=self.query.value,
            requester_name=interaction.user.display_name,
            home_channel_id=interaction.channel_id,
        )
        if embed is not None:
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send(
                message or "Updated playback.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        await self.cog._refresh_dashboard(guild)


class MusicDashboardView(discord.ui.View):
    def __init__(self, cog: "Music", guild_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.guild_id = guild_id

    def sync_state(self, player: wavelink.Player | None) -> None:
        connected = isinstance(player, wavelink.Player) and bool(player.connected)
        active = connected and player.current is not None

        self.prev_track.emoji = _app_emoji(self.cog.bot, "music_prev", "⏮️")
        self.prev_track.disabled = not (connected and _has_previous_track(player))

        if active and player is not None and player.paused:
            self.toggle_pause.label = "Resume"
            self.toggle_pause.emoji = _app_emoji(self.cog.bot, "music_play", "▶️")
            self.toggle_pause.style = discord.ButtonStyle.success
        else:
            self.toggle_pause.label = "Pause"
            self.toggle_pause.emoji = _app_emoji(self.cog.bot, "music_pause", "⏸️")
            self.toggle_pause.style = discord.ButtonStyle.primary
        self.toggle_pause.disabled = not active

        self.skip_track.emoji = _app_emoji(self.cog.bot, "music_next", "⏭️")
        self.skip_track.disabled = not active

        self.stop_player.disabled = not connected

        self.show_queue.emoji = _app_emoji(self.cog.bot, "music_list", "📋")
        has_recs = bool(self.cog._recommended.get(self.guild_id))
        self.show_queue.disabled = not (
            connected
            and player is not None
            and (player.current is not None or not player.queue.is_empty or has_recs)
        )

        self.loop_mode.disabled = not connected
        if connected and player is not None:
            self.loop_mode.label = f"Loop: {_LOOP_LABELS.get(player.queue.mode, 'Off')}"
            self.loop_mode.style = (
                discord.ButtonStyle.primary
                if player.queue.mode is not wavelink.QueueMode.normal
                else discord.ButtonStyle.secondary
            )
        else:
            self.loop_mode.label = "Loop: Off"
            self.loop_mode.style = discord.ButtonStyle.secondary

        rec_count = len(self.cog._recommended.get(self.guild_id, ()))
        self.shuffle_queue.disabled = not (
            connected
            and player is not None
            and (len(player.queue) >= 2 or rec_count >= 2)
        )
        self.volume_down.disabled = not connected or (
            player is not None and player.volume <= _MIN_VOLUME
        )
        self.volume_up.disabled = not connected or (
            player is not None and player.volume >= _MAX_VOLUME
        )
        self.add_song.disabled = False

    def disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    def _get_player(self, guild: discord.Guild | None) -> wavelink.Player | None:
        if guild is None:
            return None
        vc = guild.voice_client
        return vc if isinstance(vc, wavelink.Player) else None

    async def _require_same_voice(
        self, interaction: discord.Interaction
    ) -> wavelink.Player | None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This dashboard only works in a server.", ephemeral=True
            )
            return None
        player = self._get_player(guild)
        if player is None or not player.connected:
            await interaction.response.send_message(
                "I'm not connected to a voice channel right now.", ephemeral=True
            )
            return None
        user_voice = interaction.user.voice
        if user_voice is None or user_voice.channel != player.channel:
            await interaction.response.send_message(
                "Join my voice channel to use playback controls.", ephemeral=True
            )
            return None
        return player

    async def _update_interaction(
        self, interaction: discord.Interaction, player: wavelink.Player | None
    ) -> None:
        guild = interaction.guild
        if guild is None:
            return
        self.sync_state(player)
        embed = self.cog._build_dashboard_embed(guild, player)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(
        label="Prev", emoji="⏮️", style=discord.ButtonStyle.secondary, row=0
    )
    async def prev_track(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        previous = _pop_previous_track(player)
        if previous is None:
            await interaction.response.send_message(
                "No previous track in history yet.", ephemeral=True
            )
            return
        if player.current is not None:
            player.queue.put_at(0, player.current)
        await player.play(previous, paused=False)
        await self._update_interaction(interaction, player)

    @discord.ui.button(
        label="Pause", emoji="⏸️", style=discord.ButtonStyle.primary, row=0
    )
    async def toggle_pause(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        if not (player.connected and player.current is not None):
            await interaction.response.send_message(
                "Nothing is playing right now.", ephemeral=True
            )
            return
        await player.pause(not player.paused)
        await self._update_interaction(interaction, player)

    @discord.ui.button(
        label="Next", emoji="⏭️", style=discord.ButtonStyle.secondary, row=0
    )
    async def skip_track(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        if not (player.connected and player.current is not None):
            await interaction.response.send_message(
                "Nothing is playing right now.", ephemeral=True
            )
            return
        await self.cog._skip_or_advance(interaction.guild, player)
        await self._update_interaction(interaction, player)

    @discord.ui.button(
        label="Stop", emoji="⏹️", style=discord.ButtonStyle.danger, row=0
    )
    async def stop_player(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        await self.cog._stop_and_disconnect(interaction.guild, player)
        await self._update_interaction(interaction, None)

    @discord.ui.button(
        label="Queue", emoji="📋", style=discord.ButtonStyle.secondary, row=0
    )
    async def show_queue(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        guild = interaction.guild
        player = self._get_player(guild)
        has_recs = bool(guild and self.cog._recommended.get(guild.id))
        if guild is None or player is None or (
            player.current is None and player.queue.is_empty and not has_recs
        ):
            await interaction.response.send_message(
                "The queue is empty.", ephemeral=True
            )
            return
        embed = self.cog._build_queue_embed(guild, player)
        await interaction.response.send_message(
            embed=embed,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(
        label="Loop: Off", emoji="🔁", style=discord.ButtonStyle.secondary, row=1
    )
    async def loop_mode(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        player.queue.mode = _LOOP_CYCLE.get(
            player.queue.mode, wavelink.QueueMode.normal
        )
        await self._update_interaction(interaction, player)

    @discord.ui.button(
        label="Shuffle", emoji="🔀", style=discord.ButtonStyle.secondary, row=1
    )
    async def shuffle_queue(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        guild = interaction.guild
        recs = self.cog._recommended.get(guild.id) if guild is not None else None
        if len(player.queue) >= 2:
            player.queue.shuffle()
        elif recs is not None and len(recs) >= 2:
            items = list(recs)
            random.shuffle(items)
            recs.clear()
            recs.extend(items)
        else:
            await interaction.response.send_message(
                "Need at least 2 queued or recommended tracks to shuffle.",
                ephemeral=True,
            )
            return
        await self._update_interaction(interaction, player)

    @discord.ui.button(
        label="-10%", emoji="🔉", style=discord.ButtonStyle.secondary, row=1
    )
    async def volume_down(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        await player.set_volume(max(_MIN_VOLUME, player.volume - _VOLUME_STEP))
        await self._update_interaction(interaction, player)

    @discord.ui.button(
        label="+10%", emoji="🔊", style=discord.ButtonStyle.secondary, row=1
    )
    async def volume_up(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        player = await self._require_same_voice(interaction)
        if player is None:
            return
        await player.set_volume(min(_MAX_VOLUME, player.volume + _VOLUME_STEP))
        await self._update_interaction(interaction, player)

    @discord.ui.button(
        label="Add Song", emoji="➕", style=discord.ButtonStyle.success, row=1
    )
    async def add_song(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(AddSongModal(self.cog, self.guild_id))


class Music(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._connect_task: asyncio.Task[None] | None = None
        self._node_configs: list[tuple[str, str, str]] = _load_node_configs()
        self._configured = bool(self._node_configs)
        self._home_channels: dict[int, int] = {}
        self._dashboards: dict[int, tuple[int, int]] = {}
        self._dashboard_views: dict[int, MusicDashboardView] = {}
        self._recommended: dict[int, deque[wavelink.Playable]] = {}
        self._rec_seed_title: dict[int, str] = {}
        self._rec_tasks: dict[int, asyncio.Task[None]] = {}
        self._recent_keys: dict[int, deque[str]] = {}
        self._auto_errors: dict[int, int] = {}
        self._repost_on_start: set[int] = set()
        self._retried_keys: dict[int, set[str]] = {}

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
        for task in list(self._rec_tasks.values()):
            if not task.done():
                task.cancel()
        for guild_id in list(self._dashboards):
            guild = self.bot.get_guild(guild_id)
            if guild is not None:
                await self._retire_dashboard(guild_id, guild)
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
        self._dashboards.clear()
        self._dashboard_views.clear()
        self._recommended.clear()
        self._rec_seed_title.clear()
        self._rec_tasks.clear()
        self._recent_keys.clear()
        self._auto_errors.clear()
        self._repost_on_start.clear()
        self._retried_keys.clear()

    async def _connect_node(self) -> None:
        async def _connect_one(label: str, uri: str, password: str) -> None:
            node = wavelink.Node(
                identifier=label,
                uri=uri,
                password=password,
                inactive_player_timeout=_IDLE_TIMEOUT_SECONDS,
                retries=3,
            )
            try:
                await wavelink.Pool.connect(nodes=[node], client=self.bot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[Music] Failed to connect to Lavalink {label} ({uri}): {exc}")

        await asyncio.gather(
            *(_connect_one(label, uri, password) for label, uri, password in self._node_configs),
            return_exceptions=True,
        )

    def _connected_nodes(self) -> list[wavelink.Node]:
        ordered: list[wavelink.Node] = []
        for label, _, _ in self._node_configs:
            node = wavelink.Pool.nodes.get(label)
            if node is not None and node.status is wavelink.NodeStatus.CONNECTED:
                ordered.append(node)
        for node in wavelink.Pool.nodes.values():
            if node.status is wavelink.NodeStatus.CONNECTED and node not in ordered:
                ordered.append(node)
        return ordered

    def _is_node_ready(self) -> bool:
        return self._configured and bool(self._connected_nodes())

    def _node_error_message(self) -> str:
        if not self._configured:
            return "Music playback is currently unavailable. Please try again later."
        return "Music servers are temporarily unavailable or still starting up. Please try again in a moment."

    def _clear_guild_recs(self, guild_id: int) -> None:
        self._repost_on_start.discard(guild_id)
        task = self._rec_tasks.pop(guild_id, None)
        if task is not None and not task.done():
            task.cancel()
        self._recommended.pop(guild_id, None)
        self._rec_seed_title.pop(guild_id, None)
        self._recent_keys.pop(guild_id, None)
        self._auto_errors.pop(guild_id, None)
        self._retried_keys.pop(guild_id, None)

    def _record_recent(self, guild_id: int, track: wavelink.Playable) -> None:
        recent = self._recent_keys.setdefault(
            guild_id, deque(maxlen=_RECENT_HISTORY_LIMIT)
        )
        key = _track_key(track)
        if key not in recent:
            recent.append(key)

    async def _fetch_similar_tracks(
        self,
        seed: wavelink.Playable,
        exclude_keys: set[str],
        *,
        limit: int = _RECOMMENDED_COUNT,
    ) -> list[wavelink.Playable]:
        candidates: list[wavelink.Playable] = []

        async def _try_fetch(query: str) -> list[wavelink.Playable]:
            try:
                res = await wavelink.Pool.fetch_tracks(query)
            except Exception:
                return []
            if not res:
                return []
            if isinstance(res, wavelink.Playlist):
                return list(res.tracks)
            return list(res)

        if seed.source == "youtube" and seed.identifier:
            candidates = await _try_fetch(
                f"https://www.youtube.com/watch?v={seed.identifier}&list=RD{seed.identifier}"
            )
        elif seed.source == "spotify" and seed.identifier:
            candidates = await _try_fetch(
                f"sprec:seed_tracks={seed.identifier}&limit=12"
            )

        if not candidates:
            fallback_query = (
                f"{seed.author} mix"
                if seed.author and seed.author.lower() not in {"various artists", "unknown"}
                else (seed.title or "")
            ).strip()
            if fallback_query:
                search_res, _ = await self._search_with_fallback(fallback_query)
                if isinstance(search_res, wavelink.Playlist):
                    candidates = list(search_res.tracks)
                elif search_res:
                    candidates = list(search_res)

        # Keep top radio picks fresh without repeating recently played or queued tracks.
        pool = candidates[:15]
        random.shuffle(pool)
        chosen: list[wavelink.Playable] = []
        seen = set(exclude_keys)
        seed_label = _truncate(seed.title or "current track", 26)

        for track in pool:
            if track.is_stream or _is_same_track(track, seed):
                continue
            key = _track_key(track)
            if key in seen:
                continue
            seen.add(key)
            track.extras = {
                "requester": f"Auto · like {seed_label}",
                "recommended": True,
            }
            chosen.append(track)
            if len(chosen) >= limit:
                break
        return chosen

    def _schedule_recommendations(
        self, guild: discord.Guild, seed: wavelink.Playable
    ) -> None:
        old = self._rec_tasks.pop(guild.id, None)
        if old is not None and not old.done():
            old.cancel()
        if not self._is_node_ready():
            return

        async def _populate() -> None:
            vc = guild.voice_client
            if not isinstance(vc, wavelink.Player):
                return
            exclude = set(self._recent_keys.get(guild.id, ()))
            exclude.add(_track_key(seed))
            for queued in vc.queue:
                exclude.add(_track_key(queued))
            recs = await self._fetch_similar_tracks(
                seed, exclude, limit=_RECOMMENDED_COUNT
            )
            # Only commit if this seed is still the song currently playing.
            current_vc = guild.voice_client
            if (
                not isinstance(current_vc, wavelink.Player)
                or not current_vc.connected
                or not _is_same_track(current_vc.current, seed)
            ):
                return
            if recs:
                self._recommended[guild.id] = deque(recs)
                self._rec_seed_title[guild.id] = seed.title or "current song"
            else:
                self._recommended.pop(guild.id, None)
                self._rec_seed_title.pop(guild.id, None)
            await self._refresh_dashboard(guild)

        self._rec_tasks[guild.id] = asyncio.create_task(_populate())

    async def _skip_or_advance(
        self, guild: discord.Guild | None, player: wavelink.Player
    ) -> wavelink.Playable | None:
        old = player.current
        if (
            guild is not None
            and player.queue.is_empty
            and player.queue.mode is wavelink.QueueMode.normal
        ):
            recs = self._recommended.get(guild.id)
            if recs:
                next_rec = recs.popleft()
                await player.play(next_rec, paused=False)
                return old
        return await player.skip(force=True)

    async def _stop_and_disconnect(
        self, guild: discord.Guild | None, player: wavelink.Player
    ) -> None:
        player.queue.clear()
        if guild is not None:
            self._home_channels.pop(guild.id, None)
            self._clear_guild_recs(guild.id)
        if player.connected:
            try:
                await player.skip(force=True)
            except discord.HTTPException:
                pass
            try:
                await player.pause(False)
            except discord.HTTPException:
                pass
        await player.disconnect()

    def _build_dashboard_embed(
        self, guild: discord.Guild, player: wavelink.Player | None
    ) -> discord.Embed:
        active = (
            isinstance(player, wavelink.Player)
            and bool(player.connected)
            and player.current is not None
        )
        if not active or player is None or player.current is None:
            embed = discord.Embed(
                title="Music Player · Idle",
                description=(
                    "Nothing is playing right now.\n"
                    "Click **Add Song** below or use `/play <song>` to start!"
                ),
                color=discord.Colour.blurple(),
            )
            embed.set_footer(
                text="Fallback commands always work: /play /pause /resume /skip /stop /queue"
            )
            return embed

        track = player.current
        state = "Paused" if player.paused else "Playing"
        color = discord.Colour.orange() if player.paused else discord.Colour.green()
        if track.is_stream:
            progress = "🔴 LIVE"
        else:
            progress = _progress_bar(player.position, track.length)
            if not player.paused and track.length > 0:
                remaining_s = max(0, (track.length - player.position) / 1000)
                end_ts = int(time.time() + remaining_s)
                progress = f"{progress} · ends <t:{end_ts}:R>"
        embed = discord.Embed(
            title=f"Music Player · {state}",
            description=f"{_track_link(track)}\n{progress}",
            color=color,
        )
        if track.author:
            embed.add_field(
                name="Artist", value=_truncate(track.author, 80), inline=True
            )
        embed.add_field(name="Volume", value=f"{player.volume}%", inline=True)
        embed.add_field(
            name="Loop",
            value=_LOOP_LABELS.get(player.queue.mode, "Off"),
            inline=True,
        )
        if not player.queue.is_empty:
            upcoming = list(player.queue)
            embed.add_field(
                name=f"Up next ({len(upcoming)})",
                value=_format_queue_lines(upcoming, max_items=4),
                inline=False,
            )
        recs = list(self._recommended.get(guild.id, ()))
        if recs:
            seed_title = _truncate(self._rec_seed_title.get(guild.id, track.title or "current"), 32)
            embed.add_field(
                name=f"Recommended · like {seed_title} ({len(recs)})",
                value=_format_queue_lines(recs, max_items=3),
                inline=False,
            )
        if track.artwork and _is_http_url(track.artwork):
            embed.set_thumbnail(url=track.artwork)
        embed.set_footer(
            text=(
                f"Requested by {_get_requester(track)} · "
                "Commands also work: /play /pause /resume /skip /stop /queue"
            )
        )
        return embed

    def _build_queue_embed(
        self, guild: discord.Guild, player: wavelink.Player
    ) -> discord.Embed:
        embed = discord.Embed(
            title=f"Music queue: {guild.name}",
            color=discord.Colour.blurple(),
        )
        if player.current is not None:
            dur = "Live" if player.current.is_stream else _format_ms(player.current.length)
            embed.add_field(
                name="Now playing",
                value=f"{_track_link(player.current)} (`{dur}`)",
                inline=False,
            )
        if not player.queue.is_empty:
            upcoming = list(player.queue)
            embed.add_field(
                name=f"Up next ({len(upcoming)})",
                value=_format_queue_lines(upcoming),
                inline=False,
            )
        recs = list(self._recommended.get(guild.id, ()))
        if recs:
            seed_title = _truncate(
                self._rec_seed_title.get(
                    guild.id,
                    player.current.title if player.current else "current song",
                ),
                32,
            )
            embed.add_field(
                name=f"Recommended · like {seed_title} ({len(recs)})",
                value=_format_queue_lines(recs),
                inline=False,
            )
        embed.set_footer(
            text=(
                f"Loop: {_LOOP_LABELS.get(player.queue.mode, 'Off')} · "
                "Your songs always play before recommended"
            )
        )
        return embed

    async def _delete_dashboard_message(
        self,
        guild: discord.Guild,
        ref: tuple[int, int] | None,
        old_view: MusicDashboardView | None,
    ) -> None:
        if old_view is not None:
            old_view.disable_all()
            old_view.stop()
        if ref is None:
            return
        channel_id, message_id = ref
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, _MessageableChannel):
            return
        try:
            msg = await channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
        try:
            await msg.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            if old_view is not None:
                try:
                    await msg.edit(view=old_view)
                except discord.HTTPException:
                    pass

    async def _retire_dashboard(self, guild_id: int, guild: discord.Guild) -> None:
        ref = self._dashboards.pop(guild_id, None)
        old_view = self._dashboard_views.pop(guild_id, None)
        await self._delete_dashboard_message(guild, ref, old_view)

    async def _refresh_dashboard(
        self,
        guild: discord.Guild,
        *,
        force_idle: bool = False,
    ) -> None:
        ref = self._dashboards.get(guild.id)
        if ref is None:
            return
        channel_id, message_id = ref
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, _MessageableChannel):
            return
        if force_idle:
            player = None
        else:
            vc = guild.voice_client
            player = vc if isinstance(vc, wavelink.Player) and vc.connected else None
        view = self._dashboard_views.get(guild.id)
        if view is None:
            view = MusicDashboardView(self, guild.id)
            self._dashboard_views[guild.id] = view
        view.sync_state(player)
        embed = self._build_dashboard_embed(guild, player)
        try:
            msg = await channel.fetch_message(message_id)
            await msg.edit(embed=embed, view=view)
        except discord.NotFound:
            self._dashboards.pop(guild.id, None)
        except discord.HTTPException:
            pass

    async def _send_or_update_dashboard(
        self,
        guild: discord.Guild,
        channel: _MessageableChannel,
        *,
        force_new: bool = False,
    ) -> None:
        vc = guild.voice_client
        player = vc if isinstance(vc, wavelink.Player) and vc.connected else None
        if not force_new and guild.id in self._dashboards:
            await self._refresh_dashboard(guild)
            if guild.id in self._dashboards:
                return

        old_ref = self._dashboards.get(guild.id) if force_new else None
        old_view = self._dashboard_views.get(guild.id) if force_new else None

        view = MusicDashboardView(self, guild.id)
        view.sync_state(player)
        embed = self._build_dashboard_embed(guild, player)
        try:
            msg = await channel.send(
                embed=embed,
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            view.stop()
            return

        self._dashboards[guild.id] = (channel.id, msg.id)
        self._dashboard_views[guild.id] = view
        self._home_channels[guild.id] = channel.id

        if old_ref is not None:
            await self._delete_dashboard_message(guild, old_ref, old_view)

    async def _notify_home(self, guild: discord.Guild, message: str) -> None:
        channel_id = self._home_channels.get(guild.id)
        if channel_id is None:
            return
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, _MessageableChannel):
            return
        try:
            await channel.send(
                message, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_wavelink_node_ready(
        self, payload: wavelink.NodeReadyEventPayload
    ) -> None:
        print(
            f"[Music] Lavalink node connected: {payload.node.identifier} "
            f"({payload.node.uri})"
        )

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self, payload: wavelink.TrackExceptionEventPayload
    ) -> None:
        player = payload.player
        node_id = player.node.identifier if player is not None else "?"
        title = payload.track.title if payload.track is not None else "unknown"
        exc = payload.exception
        message = (
            exc.get("message") if isinstance(exc, dict) else getattr(exc, "message", exc)
        )
        print(
            f"[Music] Track exception on {node_id} for '{title}': {message}"
        )

    @commands.Cog.listener()
    async def on_wavelink_websocket_closed(
        self, payload: wavelink.WebsocketClosedEventPayload
    ) -> None:
        player = payload.player
        node_id = player.node.identifier if player is not None else "?"
        print(
            f"[Music] Voice websocket closed on {node_id}: "
            f"code={payload.code} reason={payload.reason!r} by_remote={payload.by_remote}"
        )
        if (
            player is not None
            and player.guild is not None
            and str(payload.code) in {"4017", "DiscordVoiceCloseType.E2EE_REQUIRED"}
        ):
            await self._notify_home(
                player.guild,
                "Couldn't maintain the voice connection right now. Please try again in a moment.",
            )

    @commands.Cog.listener()
    async def on_wavelink_track_start(
        self, payload: wavelink.TrackStartEventPayload
    ) -> None:
        player = payload.player
        if player is None or player.guild is None:
            return
        guild = player.guild
        track = payload.track
        self._auto_errors[guild.id] = 0
        self._record_recent(guild.id, track)
        self._schedule_recommendations(guild, track)
        channel_id = self._home_channels.get(guild.id)
        if channel_id is None:
            return
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, _MessageableChannel):
            return
        repost = guild.id in self._repost_on_start
        self._repost_on_start.discard(guild.id)
        await self._send_or_update_dashboard(guild, channel, force_new=repost)

    @commands.Cog.listener()
    async def on_wavelink_track_end(
        self, payload: wavelink.TrackEndEventPayload
    ) -> None:
        player = payload.player
        if player is None or player.guild is None:
            return
        guild = player.guild
        reason = getattr(payload, "reason", None)
        if reason in {"replaced", "stopped", "cleanup"}:
            return
        if reason == "loadFailed":
            failed_track = getattr(payload, "track", None)
            node_id = player.node.identifier
            print(
                f"[Music] loadFailed on {node_id} for "
                f"'{failed_track.title if failed_track else 'unknown'}'"
            )
            if failed_track is not None and player.connected:
                failed_key = _track_key(failed_track)
                failed_source = str(getattr(failed_track, "source", "") or "").lower()
                retried = self._retried_keys.setdefault(guild.id, set())
                if failed_key not in retried:
                    retried.add(failed_key)
                    query = f"{failed_track.title} {failed_track.author or ''}".strip()
                    fallback_sources: list[wavelink.TrackSource | str] = []
                    if failed_source != "jiosaavn":
                        fallback_sources.append("jssearch")
                    if failed_source != "soundcloud":
                        fallback_sources.append(wavelink.TrackSource.SoundCloud)
                    for alt_source in fallback_sources:
                        try:
                            alt_results = await wavelink.Playable.search(
                                query,
                                source=alt_source,
                                node=player.node,
                            )
                        except Exception:
                            alt_results = None
                        if alt_results:
                            alt = alt_results[0]
                            alt.extras = {"requester": _get_requester(failed_track)}
                            alt_key = _track_key(alt)
                            if alt_key in retried:
                                continue
                            retried.add(alt_key)
                            print(
                                f"[Music] Retrying '{failed_track.title}' via {alt_source} "
                                f"as '{alt.title}'"
                            )
                            try:
                                await player.play(alt, replace=True, paused=False)
                                return
                            except Exception:
                                pass

            errors = self._auto_errors.get(guild.id, 0) + 1
            self._auto_errors[guild.id] = errors
            if errors >= _MAX_AUTO_ERRORS:
                await self._notify_home(
                    guild,
                    "Several tracks couldn't be streamed right now. "
                    "Please try a different song or try again shortly.",
                )
                await self._refresh_dashboard(guild)
                return
        if (
            player.connected
            and player.queue.is_empty
            and player.queue.mode is wavelink.QueueMode.normal
        ):
            recs = self._recommended.get(guild.id)
            if recs:
                next_rec = recs.popleft()
                try:
                    await player.play(next_rec, paused=False)
                    return
                except Exception:
                    pass
        if player.queue.is_empty and player.current is None:
            await self._refresh_dashboard(guild)

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player) -> None:
        guild = player.guild
        await self._stop_and_disconnect(guild, player)
        if guild is not None:
            await self._refresh_dashboard(guild, force_idle=True)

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
            self._clear_guild_recs(guild.id)
            await self._refresh_dashboard(guild, force_idle=True)
            return

        vc = guild.voice_client
        if not isinstance(vc, wavelink.Player) or vc.channel is None:
            return
        if before.channel == vc.channel or after.channel == vc.channel:
            humans = [m for m in vc.channel.members if not m.bot]
            if not humans:
                await self._stop_and_disconnect(guild, vc)
                await self._refresh_dashboard(guild, force_idle=True)

    async def _ensure_player_for_member(
        self, guild: discord.Guild, member: discord.Member
    ) -> tuple[wavelink.Player | None, str | None]:
        author_voice = member.voice
        if author_voice is None or author_voice.channel is None:
            return None, "Join a voice channel first."

        target_channel = author_voice.channel
        me = guild.me
        if me is not None:
            perms = target_channel.permissions_for(me)
            if not (perms.connect and perms.speak):
                return (
                    None,
                    "I need Connect and Speak permissions in your voice channel.",
                )

        existing = guild.voice_client
        if isinstance(existing, wavelink.Player) and existing.connected:
            if existing.node.status is not wavelink.NodeStatus.CONNECTED:
                try:
                    await existing.disconnect()
                except discord.DiscordException:
                    pass
            else:
                if existing.channel != target_channel:
                    humans = (
                        [m for m in existing.channel.members if not m.bot]
                        if existing.channel
                        else []
                    )
                    if humans and existing.current is not None:
                        return (
                            None,
                            f"I'm already playing in {existing.channel.mention}. "
                            "Join there to control playback.",
                        )
                    await existing.move_to(target_channel)
                return existing, None

        try:
            connected = self._connected_nodes()
            preferred_node = connected[0] if connected else None
            if preferred_node is not None:
                def _player_factory(
                    client: discord.Client, channel: discord.abc.Connectable
                ) -> wavelink.Player:
                    return wavelink.Player(client, channel, nodes=[preferred_node])

                player = await target_channel.connect(
                    cls=_player_factory, self_deaf=True
                )
            else:
                player = await target_channel.connect(
                    cls=wavelink.Player, self_deaf=True
                )
            player.autoplay = wavelink.AutoPlayMode.partial
            await player.set_volume(_DEFAULT_VOLUME)
            return cast(wavelink.Player, player), None
        except Exception as exc:
            print(f"[Music] Could not join voice in {guild.name}: {exc}")
            return (
                None,
                "I couldn't join your voice channel right now. Please check my permissions and try again.",
            )

    async def _search_with_fallback(
        self, query: str, preferred_node: wavelink.Node | None = None
    ) -> tuple[list[wavelink.Playable] | wavelink.Playlist | None, str | None]:
        nodes = self._connected_nodes()
        if preferred_node is not None and preferred_node.status is wavelink.NodeStatus.CONNECTED:
            nodes = [preferred_node, *[n for n in nodes if n is not preferred_node]]
        if not nodes:
            return None, self._node_error_message()

        sources: list[wavelink.TrackSource | str | None] = (
            [None] if _is_http_url(query) else list(_search_source_order())
        )
        last_error: str | None = None

        for node in nodes:
            for source in sources:
                try:
                    results = await wavelink.Playable.search(
                        query, source=source, node=node
                    )
                except Exception as exc:
                    last_error = str(exc)
                    continue
                if results:
                    return results, None
        return None, last_error

    async def _search_and_enqueue(
        self,
        *,
        guild: discord.Guild,
        player: wavelink.Player,
        query: str,
        requester_name: str,
        home_channel_id: int | None,
    ) -> tuple[str | None, discord.Embed | None]:
        cleaned = query.strip()
        if not cleaned:
            return "Provide a song name or link.", None

        is_active = bool(player.connected) and player.current is not None
        remaining_slots = _MAX_QUEUE_SIZE - len(player.queue)
        if remaining_slots <= 0 and is_active:
            return f"The queue is full (max {_MAX_QUEUE_SIZE} tracks).", None

        results, last_error = await self._search_with_fallback(cleaned, player.node)
        if not results:
            if last_error:
                print(f"[Music] Search failed for '{cleaned}': {last_error}")
                return (
                    f"Couldn't load `{_truncate(cleaned, 60)}` right now. Please try another song or link.",
                    None,
                )
            return f"No results found for `{_truncate(cleaned, 60)}`.", None

        if home_channel_id is not None:
            self._home_channels[guild.id] = home_channel_id

        if isinstance(results, wavelink.Playlist):
            tracks = list(results.tracks)[: max(1, remaining_slots)]
            for track in tracks:
                track.extras = {"requester": requester_name}
            added = await player.queue.put_wait(tracks)
            embed = discord.Embed(
                title="Playlist added to queue",
                description=(
                    f"Added **{added}** track(s) from "
                    f"**{_truncate(results.name, 100)}**."
                ),
                color=discord.Colour.blurple(),
            )
            if not is_active:
                self._repost_on_start.add(guild.id)
                await player.play(player.queue.get(), paused=False)
            return None, embed

        track = results[0]
        track.extras = {"requester": requester_name}

        if not is_active:
            self._repost_on_start.add(guild.id)
            await player.play(track, paused=False)
            return f"Starting **{_truncate(track.title, 80)}**...", None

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
        embed.set_footer(text=f"Requested by {requester_name}")
        return None, embed

    @commands.hybrid_command(
        name="dashboard",
        description="Open an interactive music player dashboard with buttons",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def dashboard(self, ctx: commands.Context):
        guild = ctx.guild
        channel = ctx.channel
        if guild is None or not isinstance(channel, _MessageableChannel):
            await ctx.send("Use this command in a server text channel.")
            return
        await ctx.defer(ephemeral=True)
        await self._send_or_update_dashboard(guild, channel, force_new=True)
        await ctx.send(
            "Music dashboard opened above! (All commands still work anytime.)",
            ephemeral=True,
        )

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

        if not self._is_node_ready():
            await ctx.send(self._node_error_message(), ephemeral=True)
            return

        if not query.strip():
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

        player, err = await self._ensure_player_for_member(guild, ctx.author)
        if player is None:
            await ctx.send(err or "Could not join voice.", ephemeral=True)
            return

        message, embed = await self._search_and_enqueue(
            guild=guild,
            player=player,
            query=query,
            requester_name=ctx.author.display_name,
            home_channel_id=ctx.channel.id,
        )
        if embed is not None:
            await ctx.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
            if isinstance(ctx.channel, _MessageableChannel):
                await self._send_or_update_dashboard(
                    guild, ctx.channel, force_new=True
                )
        else:
            await ctx.send(
                message or "Updated playback.",
                allowed_mentions=discord.AllowedMentions.none(),
            )

    @commands.hybrid_command(
        name="pause", description="Pause the currently playing track"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def pause(self, ctx: commands.Context):
        guild = ctx.guild
        vc = guild.voice_client if guild else None
        if (
            guild is None
            or not isinstance(vc, wavelink.Player)
            or not vc.connected
            or vc.current is None
            or vc.paused
        ):
            await ctx.send("Nothing is actively playing right now.", ephemeral=True)
            return
        await vc.pause(True)
        await self._refresh_dashboard(guild)
        await ctx.send("Paused playback.")

    @commands.hybrid_command(
        name="resume", description="Resume paused music playback"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def resume(self, ctx: commands.Context):
        guild = ctx.guild
        vc = guild.voice_client if guild else None
        if (
            guild is None
            or not isinstance(vc, wavelink.Player)
            or not vc.connected
            or vc.current is None
            or not vc.paused
        ):
            await ctx.send("Playback is not paused.", ephemeral=True)
            return
        await vc.pause(False)
        await self._refresh_dashboard(guild)
        await ctx.send("Resumed playback.")

    @commands.hybrid_command(
        name="skip",
        description="Skip the current track and play the next one in queue",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def skip(self, ctx: commands.Context):
        guild = ctx.guild
        vc = guild.voice_client if guild else None
        if (
            guild is None
            or not isinstance(vc, wavelink.Player)
            or not vc.connected
            or vc.current is None
        ):
            await ctx.send("Nothing is playing right now.", ephemeral=True)
            return
        skipped = await self._skip_or_advance(guild, vc)
        title = skipped.title if skipped is not None else "current track"
        await self._refresh_dashboard(guild)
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
        await self._stop_and_disconnect(guild, vc)
        await self._refresh_dashboard(guild, force_idle=True)
        await ctx.send("Stopped playback, cleared the queue, and left voice.")

    @commands.hybrid_command(
        name="queue", description="Show the current song queue"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def queue(self, ctx: commands.Context):
        guild = ctx.guild
        vc = guild.voice_client if guild else None
        has_recs = bool(guild and self._recommended.get(guild.id))
        if (
            guild is None
            or not isinstance(vc, wavelink.Player)
            or (vc.current is None and vc.queue.is_empty and not has_recs)
        ):
            await ctx.send("The queue is empty.")
            return
        embed = self._build_queue_embed(guild, vc)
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
            or not vc.connected
            or vc.current is None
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
