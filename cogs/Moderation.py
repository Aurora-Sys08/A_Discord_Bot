from discord import app_commands
import discord
from discord.ext import commands 
import asyncio

class Moderation(commands.Cog):

    def __init__(self , bot):
        self.bot = bot

    @app_commands.command(name="ban", description="Starts a countdown and fires potanium at the user,destroying them in single hit and banning them")
    async def ban(self, interaction:discord.Interaction ,user: discord.Member):
        await interaction.response.defer(ephemeral=True)
        embed_ban = discord.Embed(
            description=f"{user.mention} would be deleted from the server in 10" , color= discord.Colour.brand_red()
        )
        msg = await interaction.channel.send(embed=embed_ban)
        i = 10
        while(i>0):
            await asyncio.sleep(1)
            embed_ban.description = f"{user.mention} would be deleted from the server in {i}"
            await msg.edit(embed=embed_ban)
            i = i -  1
        
        await user.ban(delete_message_days=7)
        embed_ban.description = f"{user.mention} successfully deleted from server!"
        embed_ban.color = discord.Colour.brand_green()
        await msg.edit(embed=embed_ban)
        


async def setup(bot):
    await bot.add_cog(Moderation(bot))