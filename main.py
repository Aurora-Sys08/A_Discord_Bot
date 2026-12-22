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
        try:
            await self.load_extension("cogs.Moderation")
            MY_GUILD = discord.Object(id=id_g)
            bot.tree.copy_global_to(guild=MY_GUILD)
            await self.tree.sync(guild=MY_GUILD)
        except Exception as e :
            print(e)

bot = Potanium(command_prefix="--", intents=intents)
bot_token = os.getenv("TOKEN")
bot.run(bot_token)