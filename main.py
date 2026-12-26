import json
import os
from pathlib import Path

import discord
from discord.ext import commands,tasks
from dotenv import load_dotenv

load_dotenv()

DEFAULT_PREFIX = "--"
PREFIXES_PATH = Path(__file__).resolve().parent.parent / "database" / "prefixes.json"


def _load_prefixes() -> dict[str, str]:
    try:
        data = json.loads(PREFIXES_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                str(k): str(v) for k, v in data.items() if isinstance(v, str) and v
            }
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {}


def _save_prefixes(prefixes: dict[str, str]) -> None:
    PREFIXES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = PREFIXES_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(prefixes, indent=2), encoding="utf-8")
    os.replace(tmp_path, PREFIXES_PATH)


def _get_prefix(bot: "Potanium", message: discord.Message):
    prefix = bot.get_guild_prefix(message.guild.id) if message.guild else DEFAULT_PREFIX
    return commands.when_mentioned_or(prefix)(bot, message)

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.presences = True


id_g = os.getenv("guildmy", "").strip()

class Potanium(commands.Bot):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cleaned_guild_dupes = False
        self.prefixes: dict[str, str] = _load_prefixes()
        self.se ={}  # All emojis of bot :D

    def get_guild_prefix(self, guild_id: int) -> str:
        return self.prefixes.get(str(guild_id), DEFAULT_PREFIX)

    def set_guild_prefix(self, guild_id: int, prefix: str) -> None:
        key = str(guild_id)
        if prefix == DEFAULT_PREFIX:
            self.prefixes.pop(key, None)
        else:
            self.prefixes[key] = prefix
        _save_prefixes(self.prefixes)

    async def setup_hook(self):

        emojis = await self.fetch_application_emojis()
        self.se = {emoji.name : emoji for emoji in emojis}
        await self.load_extension("cogs.Moderation")
        await self.load_extension("cogs.Utilities")
        await self.load_extension("cogs.Music")

        if id_g:
            target_guild = discord.Object(id=int(id_g))
            self.tree.copy_global_to(guild=target_guild)
            synced_commands = await self.tree.sync(guild=target_guild)
            print(f"Synced {len(synced_commands)} slash commands to the configured server.")

            global_commands = await self.tree.fetch_commands()
            for command in global_commands:
                await command.delete()
            if global_commands:
                print(f"Removed {len(global_commands)} duplicate global slash commands.")
        else:
            synced_commands = await self.tree.sync()
            print(
                f"Synced {len(synced_commands)} slash commands globally. "
                "slash commands time leta hain bhai."
            )

    async def on_ready(self):
        if id_g or self._cleaned_guild_dupes:
            return
        self._cleaned_guild_dupes = True

        for guild in self.guilds:
            if self.tree.get_commands(guild=guild):
                continue
            try:
                existing = await self.tree.fetch_commands(guild=guild)
                if existing:
                    self.tree.clear_commands(guild=guild)
                    await self.tree.sync(guild=guild)
                    print(
                        f"Cleared {len(existing)} stale guild slash commands from {guild.name}."
                    )
            except discord.HTTPException as exc:
                print(f"Could not clear guild commands in {guild.name}: {exc}")

bot = Potanium(command_prefix=_get_prefix, intents=intents)
bot_token = os.getenv("TOKEN")
bot.run(bot_token)