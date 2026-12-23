import json

from .lore import INITIAL_CHATS_LORE, INITIAL_KENTS_PROFILES


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS image_generation_access (
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            token TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL CHECK (state IN ('pending', 'allowed', 'denied', 'revoked')),
            PRIMARY KEY (chat_id, user_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS image_generation_quota (
            day_utc TEXT PRIMARY KEY,
            attempts INTEGER NOT NULL CHECK (attempts > 0)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS image_generation_user_quota (
            day_utc TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            attempts INTEGER NOT NULL CHECK (attempts > 0),
            PRIMARY KEY (day_utc, user_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_blocked_kents (
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY (chat_id, user_id)
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_all_consents (
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('allowed', 'denied')),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (chat_id, user_id)
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_member_sync (
            chat_id INTEGER PRIMARY KEY,
            title TEXT DEFAULT '',
            requested_at TIMESTAMP,
            last_attempt_at TIMESTAMP,
            last_synced_at TIMESTAMP,
            last_error TEXT
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_members (
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            first_name TEXT DEFAULT '',
            last_name TEXT DEFAULT '',
            username TEXT DEFAULT '',
            is_bot INTEGER NOT NULL DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (chat_id, user_id)
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_members_chat ON chat_members(chat_id);"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_sticker_levels (
            chat_id INTEGER PRIMARY KEY,
            level INTEGER NOT NULL CHECK (level BETWEEN 0 AND 3)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_reply_styles (
            chat_id INTEGER PRIMARY KEY,
            tone INTEGER NOT NULL DEFAULT 1 CHECK (tone BETWEEN 0 AND 3),
            lore INTEGER NOT NULL DEFAULT 1 CHECK (lore BETWEEN 0 AND 3)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_vocabulary (
            chat_id INTEGER NOT NULL,
            word TEXT NOT NULL,
            meaning TEXT NOT NULL,
            PRIMARY KEY (chat_id, word)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_voice_settings (
            chat_id INTEGER PRIMARY KEY,
            chance INTEGER NOT NULL CHECK (chance BETWEEN 0 AND 100)
        )
    """)
    mode_schema = """
        CREATE TABLE IF NOT EXISTS chat_reply_modes (
            chat_id INTEGER PRIMARY KEY,
            mode TEXT NOT NULL CHECK (mode IN ('normal', 'rofl', 'safe'))
        )
    """
    mode_table = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'chat_reply_modes'"
    ).fetchone()
    if mode_table and "'safe'" not in mode_table[0]:
        conn.execute("ALTER TABLE chat_reply_modes RENAME TO chat_reply_modes_legacy")
        conn.execute(mode_schema)
        conn.execute(
            "INSERT INTO chat_reply_modes SELECT chat_id, "
            "CASE WHEN mode IN ('normal', 'rofl', 'safe') THEN mode ELSE 'normal' END "
            "FROM chat_reply_modes_legacy"
        )
        conn.execute("DROP TABLE chat_reply_modes_legacy")
    else:
        conn.execute(mode_schema)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chess_games (
            chat_id INTEGER PRIMARY KEY,
            opponent_id INTEGER NOT NULL,
            bot_color TEXT NOT NULL CHECK (bot_color IN ('white', 'black')),
            fen TEXT NOT NULL,
            moves TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_trigger_phrases (
            chat_id INTEGER NOT NULL,
            phrase_key TEXT NOT NULL,
            phrase TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            added_by INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (chat_id, phrase_key)
        )
    """)
    original_tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for alternate, actual in (
        ("kent_fact_entries", "kent_facts_entries"),
        ("auto_facts", "auto_observed_facts"),
    ):
        if alternate in original_tables and actual not in original_tables:
            raise RuntimeError(
                f"Unexpected legacy table {alternate}; expected {actual}. Check DB_PATH and schema."
            )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS channel_memes (
            id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            media_type TEXT NOT NULL CHECK(media_type IN ('photo', 'video', 'animation')),
            file_id TEXT NOT NULL,
            file_unique_id TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (channel_id, message_id)
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS booru_history (
            id INTEGER PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            image_id TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (chat_id, image_id)
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_booru_recent ON booru_history(chat_id, id DESC)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pic_history (
            id INTEGER PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            query_key TEXT NOT NULL,
            url_key TEXT NOT NULL,
            digest TEXT NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pic_recent ON pic_history(chat_id, id DESC)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS meme_history (
            id INTEGER PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            meme_id INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_meme_history_chat ON meme_history(chat_id, meme_id)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            reply_to_id INTEGER,
            user_id INTEGER NOT NULL,
            user_name TEXT,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            scoped_answer INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_id_id ON messages(chat_id, id DESC);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_msg ON messages(chat_id, message_id);"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_user_id ON messages(user_id);")
    if "scoped_answer" not in {
        r[1] for r in conn.execute("PRAGMA table_info(messages)")
    }:
        conn.execute(
            "ALTER TABLE messages ADD COLUMN scoped_answer INTEGER NOT NULL DEFAULT 0"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_dialogue_owner "
        "ON messages(chat_id, user_id, message_id DESC) WHERE role = 'user';"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_answer_parent "
        "ON messages(chat_id, reply_to_id) WHERE role = 'assistant';"
    )

    # Отметки об уже обработанных Telegram-сообщениях. Защищают от повторной
    # обработки апдейта, доставленного ещё раз после перезапуска бота.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS processed_messages (
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            status TEXT NOT NULL DEFAULT 'done',
            PRIMARY KEY (chat_id, message_id)
        )
    """)
    # Older databases have no status column; pending marks are replayed after
    # a crash, done marks block a redelivery.
    processed_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(processed_messages)")
    }
    if "status" not in processed_columns:
        conn.execute(
            "ALTER TABLE processed_messages ADD COLUMN status TEXT NOT NULL DEFAULT 'done'"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_processed_messages_at "
        "ON processed_messages(processed_at)"
    )

    # Принятые, но ещё не выполненные запросы. Содержимое задания лежит в
    # payload (JSON), чтобы очередь пережила рестарт или краш процесса.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS queued_requests (
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            user_id INTEGER,
            status TEXT NOT NULL DEFAULT 'queued',
            payload TEXT NOT NULL DEFAULT '{}',
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (chat_id, message_id)
        )
    """)
    queued_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(queued_requests)")
    }
    if "user_id" not in queued_columns:
        conn.execute("ALTER TABLE queued_requests ADD COLUMN user_id INTEGER")
    # Старые строки без user_id: восстанавливаем владельца из payload, чтобы
    # /forgetme мог удалить их по user_id.
    legacy_rows = conn.execute(
        "SELECT chat_id, message_id, payload FROM queued_requests "
        "WHERE user_id IS NULL"
    ).fetchall()
    for row in legacy_rows:
        try:
            payload = json.loads(row[2] or "{}")
            author = payload.get("author") if isinstance(payload, dict) else None
            user_id = int((author or {}).get("id") or 0)
        except (TypeError, ValueError, AttributeError):
            user_id = 0
        if user_id:
            conn.execute(
                "UPDATE queued_requests SET user_id = ? "
                "WHERE chat_id = ? AND message_id = ?",
                (user_id, row[0], row[1]),
            )
    # Текст завершённых/отменённых заданий не должен храниться до prune.
    conn.execute(
        "UPDATE queued_requests SET payload = '{}' "
        "WHERE status IN ('done', 'failed', 'cancelled') AND payload != '{}'"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_queued_requests_status "
        "ON queued_requests(status, created_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_queued_requests_user "
        "ON queued_requests(user_id)"
    )

    # Таблица профилей пользователей и персональной памяти
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_profiles (
            user_id INTEGER PRIMARY KEY,
            user_name TEXT,
            first_name TEXT,
            first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            message_count INTEGER DEFAULT 1,
            facts TEXT DEFAULT '',
            persona_notes TEXT DEFAULT ''
        );
    """)

    # Авто-миграция для существующей БД
    if "persona_notes" not in {
        row[1] for row in conn.execute("PRAGMA table_info(user_profiles)")
    }:
        conn.execute(
            "ALTER TABLE user_profiles ADD COLUMN persona_notes TEXT DEFAULT '';"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_name_key ON user_profiles(LOWER(REPLACE(user_name, '@', '')));"
    )

    # Таблица профилей чатов и постоянного лора конф
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_profiles (
            chat_id INTEGER PRIMARY KEY,
            title TEXT DEFAULT '',
            chat_lore TEXT DEFAULT '',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    chat_profile_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(chat_profiles)")
    }
    if "chat_lore" not in chat_profile_columns:
        conn.execute("ALTER TABLE chat_profiles ADD COLUMN chat_lore TEXT DEFAULT ''")

    # Таблица отдельных фактов/записей лора конф (append-only с ID)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_lore_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            added_by INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_lore_chat_id ON chat_lore_entries(chat_id);"
    )

    # Таблица отдельных фактов о кентах (append-only с ID)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS kent_facts_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            added_by INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_kent_facts_user_id ON kent_facts_entries(user_id);"
    )

    # Таблица авто-подмеченных фактов о пользователях и чатах
    conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_observed_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            fact_key TEXT NOT NULL,
            fact_text TEXT NOT NULL,
            mention_count INTEGER DEFAULT 1,
            first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            confidence REAL DEFAULT 1.0,
            UNIQUE(entity_type, entity_id, fact_key)
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_auto_facts ON auto_observed_facts(entity_type, entity_id);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_auto_facts_rank ON auto_observed_facts(entity_type, entity_id, mention_count DESC, last_seen DESC);"
    )

    # Таблица частоты употребления фраз в конфе
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_phrase_frequency (
            chat_id INTEGER NOT NULL,
            phrase TEXT NOT NULL,
            frequency INTEGER DEFAULT 1,
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (chat_id, phrase)
        );
    """)

    # Авто-миграция существующих данных chat_profiles -> chat_lore_entries
    cur_chat = (
        conn.execute(
            "SELECT chat_id, chat_lore FROM chat_profiles WHERE chat_lore IS NOT NULL AND chat_lore != ''"
        )
        if "chat_lore_entries" not in original_tables
        else ()
    )
    for r in list(cur_chat):
        c_cnt = conn.execute(
            "SELECT COUNT(*) as cnt FROM chat_lore_entries WHERE chat_id = ?",
            (r["chat_id"],),
        ).fetchone()["cnt"]
        if c_cnt == 0:
            conn.execute(
                "INSERT INTO chat_lore_entries (chat_id, content, added_by) VALUES (?, ?, 0)",
                (r["chat_id"], r["chat_lore"]),
            )

    # Авто-миграция существующих данных user_profiles -> kent_facts_entries
    cur_user = (
        conn.execute(
            "SELECT user_id, persona_notes FROM user_profiles WHERE persona_notes IS NOT NULL AND persona_notes != ''"
        )
        if "kent_facts_entries" not in original_tables
        else ()
    )
    for r in list(cur_user):
        k_cnt = conn.execute(
            "SELECT COUNT(*) as cnt FROM kent_facts_entries WHERE user_id = ?",
            (r["user_id"],),
        ).fetchone()["cnt"]
        if k_cnt == 0:
            conn.execute(
                "INSERT INTO kent_facts_entries (user_id, content, added_by) VALUES (?, ?, 0)",
                (r["user_id"], r["persona_notes"]),
            )

    # Сиды/перенос запускаются один раз: удалённые факты не должны воскресать.
    for uid, pdata in (
        INITIAL_KENTS_PROFILES.items()
        if "kent_facts_entries" not in original_tables
        else ()
    ):
        conn.execute(
            """
            INSERT INTO user_profiles (user_id, user_name, first_name, persona_notes, first_seen, last_seen, message_count)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 100)
            ON CONFLICT(user_id) DO UPDATE SET
                persona_notes = CASE WHEN user_profiles.persona_notes IS NULL OR user_profiles.persona_notes = '' THEN excluded.persona_notes ELSE user_profiles.persona_notes END,
                user_name = CASE WHEN user_profiles.user_name IS NULL OR user_profiles.user_name = '' THEN excluded.user_name ELSE user_profiles.user_name END,
                first_name = CASE WHEN user_profiles.first_name IS NULL OR user_profiles.first_name = '' THEN excluded.first_name ELSE user_profiles.first_name END;
        """,
            (uid, pdata["user_name"], pdata["first_name"], pdata["notes"]),
        )
        k_cnt = conn.execute(
            "SELECT COUNT(*) as cnt FROM kent_facts_entries WHERE user_id = ?", (uid,)
        ).fetchone()["cnt"]
        if k_cnt == 0:
            conn.execute(
                "INSERT INTO kent_facts_entries (user_id, content, added_by) VALUES (?, ?, 0)",
                (uid, pdata["notes"]),
            )

    # Инициализация / обновление базового лора ключевых конф
    for cid, cdata in (
        INITIAL_CHATS_LORE.items() if "chat_lore_entries" not in original_tables else ()
    ):
        conn.execute(
            """
            INSERT INTO chat_profiles (chat_id, title, chat_lore, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id) DO UPDATE SET
                chat_lore = CASE WHEN chat_profiles.chat_lore IS NULL OR chat_profiles.chat_lore = '' THEN excluded.chat_lore ELSE chat_profiles.chat_lore END,
                title = CASE WHEN chat_profiles.title IS NULL OR chat_profiles.title = '' THEN excluded.title ELSE chat_profiles.title END;
        """,
            (cid, cdata["title"], cdata["lore"]),
        )
        c_cnt = conn.execute(
            "SELECT COUNT(*) as cnt FROM chat_lore_entries WHERE chat_id = ?", (cid,)
        ).fetchone()["cnt"]
        if c_cnt == 0:
            conn.execute(
                "INSERT INTO chat_lore_entries (chat_id, content, added_by) VALUES (?, ?, 0)",
                (cid, cdata["lore"]),
            )

    # Таблицы стикерпаков и кэшированных стикеров
    sticker_packs_schema = """
        CREATE TABLE IF NOT EXISTS sticker_packs (
            chat_id INTEGER NOT NULL DEFAULT 0,
            pack_name TEXT NOT NULL,
            title TEXT DEFAULT '',
            is_default BOOLEAN DEFAULT 0,
            added_by INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (chat_id, pack_name)
        );
    """
    sticker_pack_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(sticker_packs)").fetchall()
    }
    if sticker_pack_columns and "chat_id" not in sticker_pack_columns:
        conn.execute("ALTER TABLE sticker_packs RENAME TO sticker_packs_legacy")
        conn.execute(sticker_packs_schema)
        conn.execute(
            "INSERT INTO sticker_packs "
            "(chat_id, pack_name, title, is_default, added_by, created_at) "
            "SELECT 0, pack_name, title, is_default, added_by, created_at "
            "FROM sticker_packs_legacy"
        )
        conn.execute("DROP TABLE sticker_packs_legacy")
    else:
        conn.execute(sticker_packs_schema)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cached_stickers (
            file_id TEXT PRIMARY KEY,
            file_unique_id TEXT,
            pack_name TEXT NOT NULL,
            emoji TEXT DEFAULT '',
            file_size INTEGER DEFAULT 0,
            width INTEGER DEFAULT 0,
            height INTEGER DEFAULT 0,
            sanya_weight REAL DEFAULT 1.0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_stickers_pack ON cached_stickers(pack_name);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_stickers_emoji ON cached_stickers(emoji);"
    )
