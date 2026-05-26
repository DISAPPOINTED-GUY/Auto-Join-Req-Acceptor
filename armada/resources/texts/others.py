# resources kept separately just for style xD
ACCESS_LOCKED_TEXT = (
    "⚠️ Operational access locked.\n\n"
    "Link the bot to a channel or group to open the stats panel."
)
ACCESS_DENIED_TEXT = (
    "🚫 Operational access denied.\n\n"
    "Add the bot to a channel and complete verification to continue."
)

GLOBAL_STATS_HEADER = "⌈ ⚙️ ᴀʀᴍᴀᴅᴀ ɪɴᴛᴇʀғᴀᴄᴇ ⌋\n\n"
PERSONAL_STATS_HEADER = "⌈ 👑 ᴄᴏɴᴛʀᴏʟ ᴘᴀɴᴇʟ ⌋\n\n"
START_TEXT = (
    "<b>👋 Hi, I am the #1 Auto Join Request Acceptor Bot.</b>\n\n"
    "<code>✅ I will automatically accept and manage join requests for your groups and channels.</code>\n\n"
    "<i>“⚡ I also support high-speed pending request approval(upto 10,000/sec), channel dashboards, pause and resume controls, and more.”</i>"
)

# Plain-text variant suitable for entity-based sends (used by start UI)
START_TEXT_PLAIN = (
    "👋 Hi, I am the #1 Auto Join Request Acceptor Bot."\
    "\n\n✅ I will automatically accept and manage join requests for your groups and channels."\
    "\n\n⚡ I also support high-speed pending request approval(upto 10,000/sec), channel dashboards, pause and resume controls, and more."
)


BOT_ADMIN_REQUIRED_TEXT = (
    "⚠️ Bot admin privileges missing. Invite Users / Add Users and Promote Members are required."
)
HELP_MAIN_TEXT = "⌈ 📘 ʜᴇʟᴘ ᴘᴀɴᴇʟ ⌋\n\nChoose an operational section."
HELP_BASIC_TEXT = (
    "⌈ 📘 ʙᴀsɪᴄ ᴏᴘᴇʀᴀᴛɪᴏɴs ⌋\n\n"
    "**Core runtime behavior:**\n\n"
    "__→ Join requests are processed automatically once the bot has access.__\n"
    "**→ Use the dashboard to inspect active, paused, and recovering channels.**\n\n"
    "**→ Use /notifications, /pause, /resume, /accept, or /acceptall to control the runtime.**"
)
HELP_ADVANCED_TEXT = (
    "⌈ ⚙️ ᴀᴅᴠᴀɴᴄᴇᴅ ᴏᴘᴇʀᴀᴛɪᴏɴs ⌋\n\n"
    "Use these commands to manage runtime access, moderation, and broadcast sessions.\n\n"
    "⌈ 📌 ᴄᴏʀᴇ ᴄᴏᴍᴍᴀɴᴅs ⌋\n\n"
    "`/stats`\n"
    "→ Open the operational stats panels.\n\n"
    "`/dashboard`\n"
    "→ Open channel state, recovery, and management panels.\n\n"
    "`/acceptall <channel>`\n"
    "→ Drain the full pending queue for a channel.\n\n"
    "`/accept <channel> <limit>`\n"
    "→ Process a limited batch of pending requests.\n\n"
    "`/pause <channel>`\n"
    "→ Suspend auto-accept for a channel.\n\n"
    "`/resume <channel>`\n"
    "→ Restore auto-accept for a channel.\n\n"
    "⌈ 👑 ᴇᴍᴘᴇʀᴏʀ ᴄᴏɴᴛʀᴏʟs ⌋\n\n"
    "`/broadcast`\n"
    "→ Open the broadcast runtime.\n\n"
    "`/stop`\n"
    "→ Stop the active broadcast session."
)
HELP_OTHERS_TEXT = "⌈ 📦 ᴏᴘᴇʀᴀᴛɪᴏɴᴀʟ ʀᴇғᴇʀᴇɴᴄᴇs ⌋\n\nChoose an option."
HELP_CONTRIBUTORS_TEXT = (
    "**[👑](https://github.com/DISAPPOINTED-GUY/CYBERLEGENDS-TELEGRAPH-CONVERTOR-BOT/raw/main/doc_2024-09-14_17-37-42.mp4) [Rishisuperyo](https://t.me/Rishi_Legit) - emperor and main developer of the bot."
)
HELP_SOURCE_TEXT = "**[☹️](https://github.com/DISAPPOINTED-GUY/CYBERLEGENDS-TELEGRAPH-CONVERTOR-BOT/raw/main/skibidi_toilet_69_full_episode_reverse_lAM_FCET5QQ_299_36_43.mp4) Source code remains private. Join the network for release updates.**"

MILESTONES = [500, 1000, 2000, 5000, 10000, 20000, 50000]
