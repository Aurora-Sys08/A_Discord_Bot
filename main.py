import discord
from discord.ext import commands,tasks
from dotenv import load_dotenv
import os

load_dotenv()

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.presences = True


id_g = os.getenv("guildmy", "").strip()

class Potanium(commands.Bot):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cleaned_guild_dupes = False

    async def setup_hook(self):
        await self.load_extension("cogs.Moderation")
        await self.load_extension("cogs.Utilities")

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

bot = Potanium(command_prefix="--", intents=intents)
bot_token = os.getenv("TOKEN")
bot.run(bot_token)