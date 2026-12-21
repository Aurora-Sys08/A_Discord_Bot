import discord
from discord.ext import commands,tasks
from dotenv import load_dotenv
import os

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.presences = True

class Potanium(commands.Bot):

    async def setup_hook():
        pass

bot = Potanium()
bot_token = os.getenv("TOKEN")
bot.run(bot_token)