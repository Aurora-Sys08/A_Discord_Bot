import discord
from discord.ext import commands,tasks
from dotenv import load_dotenv
import os

load_dotenv()

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.presences = True


id_g = os.getenv("guildmy")

class Potanium(commands.Bot):

    async def setup_hook(self):
        await self.load_extension("cogs.Moderation")
        await self.load_extension("cogs.Utilities")

        if id_g:
            target_guild = discord.Object(id=int(id_g))
            self.tree.copy_global_to(guild=target_guild)
            synced_commands = await self.tree.sync(guild=target_guild)
            print(f"Synced {len(synced_commands)} slash commands to the configured server.")
        else:
            synced_commands = await self.tree.sync()
            print(
                f"Synced {len(synced_commands)} slash commands globally. "
                "slash commands time leta hain bhai."
            )

bot = Potanium(command_prefix="--", intents=intents)
bot_token = os.getenv("TOKEN")
bot.run(bot_token)