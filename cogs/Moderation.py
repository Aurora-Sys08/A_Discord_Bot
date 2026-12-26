from discord import app_commands 
import discord
import os
from discord.ext import commands 
import asyncio
from datetime import timedelta
import json
from datetime import datetime , timezone
from pathlib import Path


_DEFAULT_WARNS_FILE = (
    Path(__file__).resolve().parent.parent.parent / "database" / "warns.json"
)
WARNS_FILE = Path(os.getenv("warns") or _DEFAULT_WARNS_FILE)

class Moderation(commands.Cog):

    def __init__(self , bot):
        self.bot = bot

    def _load_warns(self) -> dict:
        if not WARNS_FILE.exists():
            return {}
        try:
            with WARNS_FILE.open("r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
        
    def _save_warns(self, data: dict) -> None:
        WARNS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = WARNS_FILE.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
        os.replace(tmp_path, WARNS_FILE)
        
    @commands.hybrid_command(name="kick", description="Potanium kicks off the user!")
    @commands.has_permissions(kick_members =True)
    async def kick(self, interaction: commands.Context, user: discord.Member):
        embed_kick = discord.Embed(description=f"{user.mention} has been kicked!" , 
                                   title="<:moderator:1585188873284231310> Moderation Action",
                                   color=discord.Colour.brand_red())
        embed_kick.set_thumbnail(url=f"{user.display_avatar.url}")
        embed_kick.add_field(value=f"\t<:bullet:1585188728928739328> {user.global_name}" ,name="Name :")
        embed_kick.add_field(value=f"\t<:bullet:1585188728928739328> {user.joined_at.strftime("%d/%m/%y")}" ,name="Date Joined :")
        embed_kick.set_footer(
            text=f"Action carried by {interaction.author.display_name}",
            icon_url=user.display_icon.url(),
        )
        await user.kick(reason=f"{interaction.author.name} kicked {user.name}")
        await interaction.send(embed=embed_kick)

    @commands.hybrid_command(name="ban", description="Potanium bans the user!")
    @commands.has_permissions(ban_members=True)
    async def ban(self,interaction: commands.Context,user: discord.Member,delete_days: commands.Range[int, 0, 7] = 0,):
            embed_ban = discord.Embed(
                description=f"{user.mention} has been banned!",
                title=f"{self.bot.se.get("banned")} Moderation Action",
                color=discord.Colour.brand_red(),
            )
            embed_ban.set_thumbnail(url=f"{user.display_avatar.url}")
            embed_ban.add_field(
                name="Name :",
                value=f"\t{self.bot.se.get("bullet")} {user.global_name or user.name}",
            )
            embed_ban.add_field(
                name="Date Joined :",
                value=f"\t{self.bot.se.get("bullet")} {user.joined_at.strftime('%d/%m/%y')}",
            )
            embed_ban.add_field(
                name="Messages Deleted :",
                value=f"\t{self.bot.se.get("bullet")} {delete_days} day(s)",
            )
            embed_ban.set_footer(
            text=f"Action carried by {interaction.author.display_name}",
            icon_url=interaction.author.display_avatar.url,
            )
            await user.ban(
                reason=f"{interaction.author.name} banned {user.name}",
                delete_message_seconds=delete_days * 86400,
            )
            await interaction.send(embed=embed_ban)

    @commands.hybrid_command(name="timeout", description="Potanium times out the user!")
    @commands.has_permissions(kick_members = True)
    async def timeout(
        self,
        interaction: commands.Context,
        user: discord.Member,
        minutes: commands.Range[int, 1, 40320],
    ):
        embed_timeout = discord.Embed(
            description=f"{user.mention} has been timed out!",
            title=f"{self.bot.se.get("kicked")} Moderation Action",
            color=discord.Colour.brand_red(),   
        )
        embed_timeout.set_thumbnail(url=f"{user.display_avatar.url}")
        embed_timeout.add_field(
            name="Name :",
            value=f"\t{self.bot.se.get("bullet")} {user.global_name or user.name}",
        )
        embed_timeout.add_field(
            name="Date Joined :",
            value=f"\t{self.bot.se.get("bullet")} {user.joined_at.strftime('%d/%m/%y')}",
        )
        embed_timeout.add_field(
            name="Duration :",
            value=f"\t{self.bot.se.get("bullet")} {minutes} min",
        )
        embed_timeout.set_footer(
            text=f"Action carried by {interaction.author.display_name}",
            icon_url=user.display_icon.url(),
        )
        await user.timeout(
            timedelta(minutes=minutes),
            reason=f"{interaction.author.name} timed out {user.name} for {minutes}m",
        )
        await interaction.send(embed=embed_timeout)

    @commands.hybrid_command(name="unban", description="Potanium unbans the user!")
    @commands.has_permissions(ban_members=True)
    async def unban(
        self,
        interaction: commands.Context,
        user: discord.User,
        *,
        reason: str = "No reason provided",
    ):
        try:
            await interaction.guild.unban(
                user, reason=f"{interaction.author.name} unbanned {user.name}: {reason}"
            )
        except discord.NotFound:
            return await interaction.send(
                f"{self.bot.se.get('cross')} {user.mention} is not banned.",
                ephemeral=True,
            )

        embed_unban = discord.Embed(
            description=f"{user.mention} has been unbanned!",
            title=f"{self.bot.se.get('tick')} Moderation Action",
            color=discord.Colour.brand_red(),
        )
        embed_unban.set_thumbnail(url=user.display_avatar.url)
        embed_unban.add_field(
            name="Name :",
            value=f"\t{self.bot.se.get('bullet')} {user.global_name or user.name}",
        )
        embed_unban.add_field(
            name="Reason :",
            value=f"\t{self.bot.se.get('bullet')} {reason}",
        )
        embed_unban.set_footer(
            text=f"Action carried by {interaction.author.display_name}",
            icon_url=interaction.author.display_avatar.url,
        )
        await interaction.send(embed=embed_unban)

    @commands.guild_only()
    @commands.hybrid_command(name="warn", description="Potanium warns the user!")
    @commands.has_permissions(moderate_members=True)
    async def warn(
        self,
        interaction: commands.Context,
        user: discord.Member,
        *,
        reason: str = "No reason provided",
    ):
        data = self._load_warns()
        guild_id = str(interaction.guild.id)
        user_id = str(user.id)

        guild_warns = data.setdefault(guild_id, {})
        user_warns = guild_warns.setdefault(user_id, [])

        next_id = max((w["id"] for w in user_warns), default=0) + 1
        user_warns.append(
            {
                "id": next_id,
                "reason": reason,
                "moderator_id": interaction.author.id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        self._save_warns(data)

        embed_warn = discord.Embed(
            description=(
                f"{user.mention} has been warned! (`#{next_id}`)\n"
            ),
            title=f"{self.bot.se.get('moderator')} Moderation Action",
            color=discord.Colour.brand_red(),
        )
        embed_warn.set_thumbnail(url=user.display_avatar.url)
        embed_warn.add_field(
            name="Name :",
            value=f"\t{self.bot.se.get('bullet')} {user.global_name or user.name}",
        )
        embed_warn.add_field(
                    name="Reason :",
                    value=f"\t{self.bot.se.get('bullet')} {reason}",
        )
        embed_warn.add_field(
            name="Total Warns :",
            value=f"\t{self.bot.se.get('bullet')} {len(user_warns)}",
        )
        embed_warn.set_footer(
            text=f"Action carried by {interaction.author.display_name}",
            icon_url=interaction.author.display_avatar.url,
        )
        await interaction.send(embed=embed_warn)

    @commands.guild_only()
    @commands.hybrid_command(name="warns", description="Check warnings received by a user!")
    @commands.has_permissions(moderate_members=True)
    async def warns(self, interaction: commands.Context, user: discord.User):
        if interaction.guild is None:
            return await interaction.send("This command can only be used in a server.", ephemeral=True)
        data = self._load_warns()
        guild_id = str(interaction.guild.id)
        user_id = str(user.id)

        user_warns = data.get(guild_id, {}).get(user_id, [])

        if user_warns:
            warn_lines = "\n".join(
                f"{self.bot.se.get('bullet')} **`#{w['id']}`** — {w['reason']}"
                for w in user_warns
            )
            description = f"Warning history for {user.mention}:\n\n{warn_lines}"
        else:
            description = f"{user.mention} has no warnings."

        embed_warns = discord.Embed(
            description=description,
            title=f"{self.bot.se.get('info')} User Warnings",
            color=discord.Colour.brand_red(),
        )
        embed_warns.set_thumbnail(url=user.display_avatar.url)
        embed_warns.add_field(
            name="Name :",
            value=f"\t{self.bot.se.get('bullet')} {user.global_name or user.name}",
        )
        embed_warns.add_field(
            name="Total Warns :",
            value=f"\t{self.bot.se.get('bullet')} {len(user_warns)}",
        )
        embed_warns.set_footer(
            text=f"Requested by {interaction.author.display_name}",
            icon_url=interaction.author.display_avatar.url,
        )
        await interaction.send(embed=embed_warns)
        

    
async def setup(bot):
    await bot.add_cog(Moderation(bot))

    