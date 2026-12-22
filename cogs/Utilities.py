from urllib.parse import urlsplit

import discord
from discord import app_commands
from discord.ext import commands


class Utilities(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="ping", description="Show the bot's response latency")
    async def ping(self, ctx: commands.Context):
        latency_ms = round(self.bot.latency * 1000)
        await ctx.send(f"Pong! WebSocket latency: **{latency_ms} ms**")

    @commands.hybrid_command(
        name="userinfo", description="Show information about a server member"
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def userinfo(
        self, ctx: commands.Context, member: discord.Member | None = None
    ):
        target = member or ctx.author
        if not isinstance(target, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return

        embed = discord.Embed(
            title=f"User information: {target}",
            color=discord.Colour.blurple(),
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="User ID", value=target.id, inline=True)
        embed.add_field(
            name="Account created",
            value=f"<t:{int(target.created_at.timestamp())}:F>",
            inline=False,
        )

        if target.joined_at is not None:
            embed.add_field(
                name="Joined server",
                value=f"<t:{int(target.joined_at.timestamp())}:F>",
                inline=False,
            )

        embed.add_field(name="Top role", value=target.top_role.mention, inline=True)
        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="serverinfo", description="Show information about this server"
    )
    async def serverinfo(self, ctx: commands.Context):
        guild = ctx.guild
        if guild is None:
            await ctx.send("This command can only be used in a server.")
            return

        embed = discord.Embed(
            title=guild.name,
            color=discord.Colour.blurple(),
        )
        if guild.icon is not None:
            embed.set_thumbnail(url=guild.icon.url)

        embed.add_field(name="Server ID", value=guild.id, inline=True)
        embed.add_field(name="Owner", value=f"<@{guild.owner_id}>", inline=True)
        embed.add_field(
            name="Members", value=guild.member_count or "Unknown", inline=True
        )
        embed.add_field(
            name="Created",
            value=f"<t:{int(guild.created_at.timestamp())}:F>",
            inline=False,
        )
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="avatar", description="Show a member's profile picture")
    async def avatar(
        self, ctx: commands.Context, member: discord.Member | None = None
    ):
        target = member or ctx.author
        avatar_url = target.display_avatar.url
        embed = discord.Embed(
            title=f"{target.display_name}'s avatar",
            color=discord.Colour.blurple(),
        )
        embed.set_image(url=avatar_url)
        embed.add_field(name="Open image", value=f"[Click here]({avatar_url})")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="embed", description="Create a custom embed")
    @app_commands.describe(
        title="Embed title",
        description="Embed description",
        color_hex="Six-digit hex color, with or without #",
        footer="Optional footer text",
        image_url="Optional image URL",
        thumbnail_url="Optional thumbnail URL",
    )
    async def custom_embed(
        self,
        ctx: commands.Context,
        title: str,
        description: str,
        color_hex: str = "5865F2",
        footer: str | None = None,
        image_url: str | None = None,
        thumbnail_url: str | None = None,
    ):
        if not title.strip() or len(title) > 256:
            await ctx.send("The title must contain 1 to 256 characters.")
            return
        if not description.strip() or len(description) > 4096:
            await ctx.send("The description must contain 1 to 4096 characters.")
            return
        if footer is not None and len(footer) > 2048:
            await ctx.send("The footer cannot exceed 2048 characters.")
            return
        if len(title) + len(description) + len(footer or "") > 6000:
            await ctx.send("The combined embed text cannot exceed 6000 characters.")
            return

        normalized_color = color_hex.strip().removeprefix("#")
        try:
            color = discord.Colour(int(normalized_color, 16))
        except ValueError:
            await ctx.send("Use a six-digit hex color, such as `#5865F2`.")
            return
        if len(normalized_color) != 6:
            await ctx.send("Use a six-digit hex color, such as `#5865F2`.")
            return

        for label, image in (
            ("Image URL", image_url),
            ("Thumbnail URL", thumbnail_url),
        ):
            if image is not None:
                try:
                    parsed_url = urlsplit(image)
                except ValueError:
                    await ctx.send(f"{label} must be a valid HTTP or HTTPS URL.")
                    return
                if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                    await ctx.send(f"{label} must be a valid HTTP or HTTPS URL.")
                    return

        embed = discord.Embed(title=title, description=description, color=color)
        if footer:
            embed.set_footer(text=footer)
        if image_url:
            embed.set_image(url=image_url)
        if thumbnail_url:
            embed.set_thumbnail(url=thumbnail_url)

        await ctx.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Utilities(bot))