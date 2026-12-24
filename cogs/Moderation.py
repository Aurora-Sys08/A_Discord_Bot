from discord import app_commands 
import discord
from discord.ext import commands 
import asyncio
from datetime import timedelta

class Moderation(commands.Cog):

    def __init__(self , bot):
        self.bot = bot

    @commands.hybrid_command(name="ban", description="Starts a countdown and fires potanium at the user,destroying them in single hit and banning them")
    async def ban(self, interaction:discord.Interaction ,user: discord.Member):
        await interaction.response.defer(ephemeral=True)
        

    @commands.hybrid_command(name="kick", description="Potanium kicks off the user!")
    async def kick(self, interaction: commands.Context, user: discord.Member):
        embed_kick = discord.Embed(description=f"{user.mention} has been kicked!" , 
                                   title="<:moderator:1585188873284231310> Moderation Action",
                                   color=discord.Colour.brand_red())
        embed_kick.set_thumbnail(url=f"{user.display_avatar.url}")
        embed_kick.add_field(value=f"\t<:bullet:1585188728928739328> {user.global_name}" ,name="Name :")
        embed_kick.add_field(value=f"\t<:bullet:1585188728928739328> {user.joined_at.strftime("%d/%m/%y")}" ,name="Date Joined :")
        # await user.kick(reason=f"{interaction.author.name} kicked {user.name}")
        await interaction.send(embed=embed_kick)

    @commands.hybrid_command(name="ban", description="Potanium bans the user!")
    async def ban(self,interaction: commands.Context,user: discord.Member,delete_days: commands.Range[int, 0, 7] = 0,):
            embed_ban = discord.Embed(
                description=f"{user.mention} has been banned!",
                title="<:moderator:1585188873284231310> Moderation Action",
                color=discord.Colour.brand_red(),
            )
            embed_ban.set_thumbnail(url=f"{user.display_avatar.url}")
            embed_ban.add_field(
                name="Name :",
                value=f"\t<:bullet:1585188728928739328> {user.global_name or user.name}",
            )
            embed_ban.add_field(
                name="Date Joined :",
                value=f"\t<:bullet:1585188728928739328> {user.joined_at.strftime('%d/%m/%y')}",
            )
            embed_ban.add_field(
                name="Messages Deleted :",
                value=f"\t<:bullet:1585188728928739328> {delete_days} day(s)",
            )
            # await user.ban(
            #     reason=f"{interaction.author.name} banned {user.name}",
            #     delete_message_seconds=delete_days * 86400,
            # )
            await interaction.send(embed=embed_ban)

    @commands.hybrid_command(name="timeout", description="Potanium times out the user!")
    async def timeout(
        self,
        interaction: commands.Context,
        user: discord.Member,
        minutes: commands.Range[int, 1, 40320],
    ):
        embed_timeout = discord.Embed(
            description=f"{user.mention} has been timed out!",
            title="<:moderator:1585188873284231310> Moderation Action",
            color=discord.Colour.brand_red(),
        )
        embed_timeout.set_thumbnail(url=f"{user.display_avatar.url}")
        embed_timeout.add_field(
            name="Name :",
            value=f"\t<:bullet:1585188728928739328> {user.global_name or user.name}",
        )
        embed_timeout.add_field(
            name="Date Joined :",
            value=f"\t<:bullet:1585188728928739328> {user.joined_at.strftime('%d/%m/%y')}",
        )
        embed_timeout.add_field(
            name="Duration :",
            value=f"\t<:bullet:1585188728928739328> {minutes} min(s)",
        )
        #  await user.timeout(
        #     timedelta(minutes=minutes),
        #     reason=f"{interaction.author.name} timed out {user.name} for {minutes}m",
        # )
        await interaction.send(embed=embed_timeout)

        

    
async def setup(bot):
    await bot.add_cog(Moderation(bot))