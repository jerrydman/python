"""
Author: Jerry Reid
Instagram & TikTok Embed Fixer Discord Bot
5/28/2026
"""

import os
import re
import asyncio
import logging

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("embed-fixer")


DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")

# Tried in order. The first one is used for the initial repost; if Discord
# doesn't produce a proper embed, the bot edits the message to the next one.
INSTAGRAM_PROXIES = [
    "instagramfix.com",   # confirmed working 2026-12-10
    "toinstagram.com",
    "gginstagram.com",
    "ddinstagram.com",
    "eeinstagram.com",
]
MAX_PROXY_TRIES = 4       # total proxies attempted per message
EMBED_WAIT      = 3       # seconds to wait for Discord to build the embed

TIKTOK_FIX_DOMAIN    = "tnktok.com"

INSTAGRAM_RE = re.compile(
    r"(https?://(?:www\.)?instagram\.com/"
    r"(?:p|reel|tv|stories)/[^\s<>\"]+)",
    re.IGNORECASE,
)

TIKTOK_RE = re.compile(
    r"(https?://(?:(?:www\.|vm\.)?tiktok\.com)/[^\s<>\"]+)",
    re.IGNORECASE,
)

intents = discord.Intents.default()
intents.message_content = True
intents.messages = True

bot = commands.Bot(command_prefix=commands.when_mentioned, intents=intents)



def clean_instagram_url(url: str) -> str:
    """Drop tracking params (?igsh=, ?hvrq=...) that can break proxy embeds.
    Keeps carousel position by turning ?img_index=N into a /N path suffix."""
    base = url.split("#")[0].split("?")[0]
    m = re.search(r"[?&]img_index=(\d+)", url)
    if m and "/p/" in base:
        base = base.rstrip("/") + f"/{m.group(1)}"
    return base


def fix_instagram(url: str, domain: str | None = None) -> str:
    domain = domain or INSTAGRAM_PROXIES[0]
    return re.sub(
        r"(?:www\.)?instagram\.com", domain, clean_instagram_url(url),
        flags=re.IGNORECASE,
    )


def embed_ok(msg: discord.Message, need_video: bool) -> bool:
    """True if Discord built a usable embed. Reels/TV need an actual video
    embed; a thumbnail-only embed means the proxy failed to get the video."""
    if not msg.embeds:
        return False
    if need_video:
        return any(e.type == "video" or e.video.url for e in msg.embeds)
    return True


async def embed_with_fallback(webhook, channel, sent, need_video: bool):
    """Wait for an embed; if it's missing/thumbnail-only, edit the message to
    the next proxy and re-check. Returns the final message, or None if every
    proxy failed."""
    current = INSTAGRAM_PROXIES[0]
    tried = INSTAGRAM_PROXIES[:MAX_PROXY_TRIES]

    for i, domain in enumerate(tried):
        if i > 0:
            sent = await channel.fetch_message(sent.id)
            await webhook.edit_message(
                sent.id, content=sent.content.replace(current, domain)
            )
            current = domain
        await asyncio.sleep(EMBED_WAIT)
        sent = await channel.fetch_message(sent.id)
        if embed_ok(sent, need_video):
            log.info(f"Embed OK via {domain}")
            return sent
        log.warning(f"No usable embed via {domain}")
    return None


def fix_tiktok(url: str) -> str:
    return re.sub(r"(?:www\.|vm\.)?tiktok\.com", TIKTOK_FIX_DOMAIN, url, flags=re.IGNORECASE)


def should_skip(url: str, content: str) -> bool:
    if f"<{url}>" in content:
        return True
    idx = content.find(url)
    if idx > 0 and content[idx - 1] == "$":
        return True
    return False


def has_instagram(content: str) -> bool:
    return any(not should_skip(url, content) for url in INSTAGRAM_RE.findall(content))


def find_and_fix(content: str) -> tuple[str, int]:
    fixed = content
    count = 0

    for url in INSTAGRAM_RE.findall(content):
        if not should_skip(url, content):
            fixed = fixed.replace(url, fix_instagram(url))
            count += 1

    for url in TIKTOK_RE.findall(content):
        if not should_skip(url, content):
            fixed = fixed.replace(url, fix_tiktok(url))
            count += 1

    return fixed, count


async def get_or_create_webhook(channel: discord.TextChannel) -> discord.Webhook:
    webhooks = await channel.webhooks()
    for wh in webhooks:
        if wh.user == bot.user:
            return wh
    return await channel.create_webhook(name="Embed Fixer")



@bot.event
async def on_ready():
    log.info(f"Logged in as {bot.user} (ID: {bot.user.id})")
    invite = discord.utils.oauth_url(
        bot.user.id,
        permissions=discord.Permissions(
            read_messages=True,
            send_messages=True,
            manage_messages=True,
            manage_webhooks=True,
            read_message_history=True,
            add_reactions=True,
        ),
    )
    log.info(f"Invite URL: {invite}")


@bot.event
async def on_message(message: discord.Message):
    if not message.guild or message.author.bot:
        return

    await bot.process_commands(message)

    fixed_content, count = find_and_fix(message.content)

    if count == 0:
        return

    needs_embed_check = has_instagram(message.content)

    try:
        webhook = await get_or_create_webhook(message.channel)
        original_content = message.content
        await message.delete()
        sent = await webhook.send(
            content=fixed_content,
            username=message.author.display_name,
            avatar_url=message.author.display_avatar.url,
            wait=True,
        )
        await sent.add_reaction("❌")

        if needs_embed_check:
            need_video = bool(re.search(r"instagram\.com/(?:reel|tv)/", original_content, re.IGNORECASE))
            result = await embed_with_fallback(webhook, message.channel, sent, need_video)
            if result is None:
                try:
                    await sent.delete()
                except discord.NotFound:
                    pass
                await message.channel.send(original_content)
                log.info(
                    f"Sensitive content detected, restored original link for "
                    f"{message.author} in #{message.channel}"
                )
                return

        log.info(f"Fixed {count} link(s) for {message.author} in #{message.channel}")

    except discord.Forbidden:
        log.warning(
            f"Missing permissions in #{message.channel} ({message.guild}). "
            "Falling back to plain reply."
        )
        await message.reply(
            f"**Fixed embed{'s' if count > 1 else ''}:**\n{fixed_content}",
            mention_author=False,
        )


@bot.event
async def on_reaction_add(reaction: discord.Reaction, user: discord.User):
    if user.bot or str(reaction.emoji) != "❌":
        return

    msg = reaction.message
    if not msg.webhook_id:
        return

    try:
        webhook = await bot.fetch_webhook(msg.webhook_id)
        if webhook.user != bot.user:
            return
    except discord.NotFound:
        return

    if user.display_name == msg.author.name:
        await msg.delete()
        log.info(f"{user} deleted their fixed message in #{msg.channel}")



@bot.command(name="sync")
@commands.is_owner()
async def sync_commands(ctx: commands.Context):
    synced = await bot.tree.sync(guild=ctx.guild)
    await ctx.send(f"✅ Synced {len(synced)} command(s) to this server.")


@bot.tree.command(name="fix", description="Manually fix an Instagram or TikTok link")
async def fix_command(interaction: discord.Interaction, url: str):
    if INSTAGRAM_RE.match(url):
        await interaction.response.send_message(fix_instagram(url))
    elif TIKTOK_RE.match(url):
        await interaction.response.send_message(fix_tiktok(url))
    else:
        await interaction.response.send_message(
            "❌ That doesn't look like an Instagram or TikTok URL.", ephemeral=True
        )


@bot.tree.command(name="ignore-me", description="Stop the bot from fixing your links")
async def ignore_me(interaction: discord.Interaction):
    await interaction.response.send_message(
        "⚠️ Ignore list not yet implemented. "
        "Prefix any link with `$` or wrap it in `<>` to skip fixing it.",
        ephemeral=True,
    )


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise RuntimeError("DISCORD_TOKEN is not set. Add it to your .env file.")
    bot.run(DISCORD_TOKEN)