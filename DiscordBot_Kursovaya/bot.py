import discord
from discord.ext import commands
import os
import logging
from dotenv import load_dotenv
from collections import defaultdict
import asyncio
from concurrent.futures import ThreadPoolExecutor
import random
from datetime import datetime, timedelta

try:
    from llama_cpp import Llama

    LLAMA_AVAILABLE = True
except ImportError:
    LLAMA_AVAILABLE = False
    print("❌ Ошибка: Библиотека 'llama-cpp-python' не установлена!")
    Llama = None

load_dotenv()
TOKEN = os.getenv('DISCORD_TOKEN')
AI_CHANNEL_ID = int(os.getenv('AI_CHANNEL_ID', 0))
system_prompt = """Ты полезный AI-ассистент для Discord-сервера. Отвечай на русском языке кратко и по делу.

ВАЖНО: Если пользователь спрашивает о твоих возможностях, командах, функционале или что ты умеешь — ОБЯЗАТЕЛЬНО порекомендуй использовать команду !help.

Примеры ответов на такие вопросы:
"Какие у тебя команды?" → "Мои команды можно посмотреть с помощью !help. Также есть отдельные категории: !help ai, !help moderation, !help utils."
"Что ты умеешь?" → "Я умею общаться, помогать с вопросами, а также у меня есть команды модерации и утилиты. Введи !help, чтобы увидеть всё, что я могу!"
"Расскажи о себе" → "Я AI-ассистент на базе модели Saiga-Llama-3-8B. Мои команды можно посмотреть через !help. Чем могу помочь?"

Если вопрос не о командах — просто ответь на него по существу."""

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("bot_actions.log", encoding='utf-8'),
        logging.StreamHandler()]
)
logger = logging.getLogger('discord_bot')

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

active_polls = {}

bot = commands.Bot(command_prefix='!', intents=intents, help_command=None)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "models", "saiga_llama3_8b-q4_k_m.gguf")

llm = None
conversation_history = defaultdict(list)
warns = defaultdict(list)
reminders = {}
chat_stats = defaultdict(lambda: {"requests": 0, "total_time": 0})

executor = ThreadPoolExecutor(max_workers=1)


def load_model_sync():
    global llm

    if not LLAMA_AVAILABLE:
        logger.error("❌ Библиотека llama-cpp-python не установлена")
        return False

    if os.path.exists(MODEL_PATH):
        logger.info(f"🧠 Загрузка модели из: {MODEL_PATH}")
        try:
            llm = Llama(
                model_path=MODEL_PATH,
                n_ctx=4096,
                n_threads=2,
                n_gpu_layers=0,
                verbose=False
            )
            logger.info("✅ Saiga-Llama-3-8B успешно загружена!")
            return True
        except Exception as e:
            logger.error(f"❌ Ошибка загрузки модели: {e}")
            llm = None
            return False
    else:
        logger.error(f"❌ Файл модели не найден: {MODEL_PATH}")
        logger.info(f"Ожидаемый путь: {MODEL_PATH}")
        return False


async def load_model_async():
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(executor, load_model_sync)


def generate_response_sync(prompt):
    if llm is None:
        return "Модель ещё не загружена. Подождите немного."

    try:
        response = llm(
            prompt,
            max_tokens=500,
            temperature=0.7,
            top_p=0.9,
            repeat_penalty=1.1,
            echo=False,
            stop=["user:", "User:", "Human:", "\n\n\n"]
        )

        answer = response['choices'][0]['text'].strip()

        if not answer or len(answer) < 5:
            logger.warning("Получен пустой ответ, пробую перегенерировать...")
            response = llm(
                prompt,
                max_tokens=300,
                temperature=0.8,
                top_p=0.95,
                repeat_penalty=1.2,
                echo=False
            )
            answer = response['choices'][0]['text'].strip()

            if not answer:
                answer = "Извините, не могу сформулировать ответ на этот вопрос."

        answer = answer.replace('<|eot_id|>', '').replace('<|start_header_id|>', '').replace('<|end_header_id|>', '')

        return answer
    except Exception as e:
        logger.error(f"Ошибка генерации: {e}")
        return f"Ошибка при генерации ответа: {str(e)[:100]}"


async def generate_response_async(prompt):
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(executor, generate_response_sync, prompt)


async def safe_reply(message, content):
    if not content or len(content.strip()) == 0:
        content = "Не могу сформулировать ответ."

    try:
        if len(content) > 2000:
            for i in range(0, len(content), 2000):
                await message.reply(content[i:i + 2000])
        else:
            await message.reply(content)
    except discord.errors.HTTPException as e:
        if "Unknown message" in str(e):
            logger.warning(f"Не удалось ответить на сообщение {message.id}, отправляю в канал")
            if len(content) > 2000:
                for i in range(0, len(content), 2000):
                    await message.channel.send(f"{message.author.mention}, {content[i:i + 2000]}")
            else:
                await message.channel.send(f"{message.author.mention}, {content}")
        else:
            logger.error(f"HTTP ошибка: {e}")
            try:
                await message.channel.send(f"{message.author.mention}, Не удалось отправить ответ.")
            except:
                pass
    except Exception as e:
        logger.error(f"Неожиданная ошибка: {e}")
        try:
            await message.channel.send(f"{message.author.mention}, Произошла ошибка.")
        except:
            pass

"===============События==============="

@bot.event
async def on_ready():
    logger.info(f'✅ Бот {bot.user} запущен!')
    logger.info(f'📡 AI канал: {AI_CHANNEL_ID}')

    if not LLAMA_AVAILABLE:
        logger.error("❌ НЕ УСТАНОВЛЕНА БИБЛИОТЕКА llama-cpp-python")
        await bot.change_presence(activity=discord.Game(name="❌ Ошибка: нет библиотеки"))
        return

    if llm is None:
        asyncio.create_task(load_model_async())
        logger.info("🔄 Загрузка модели в фоновом режиме...")
        await bot.change_presence(activity=discord.Game(name="!help | Saiga-Llama3"))
    else:
        await bot.change_presence(activity=discord.Game(name="!help | Saiga-Llama3"))


@bot.event
async def on_message(message):
    if message.author == bot.user:
        return

    if len(message.content) > 1000:
        await safe_reply(message, "⚠️ Сообщение слишком длинное! Максимум 1000 символов.")
        return

    if message.channel.id == AI_CHANNEL_ID:
        if not LLAMA_AVAILABLE:
            await safe_reply(message,
                             "❌ Библиотека llama-cpp-python не установлена!")
            await bot.process_commands(message)
            return

        if llm is None:
            await safe_reply(message, "⏳ Модель ещё загружается. Подождите 2-3 минуты...")
            await bot.process_commands(message)
            return

        async with message.channel.typing():
            try:
                start_time = datetime.now()
                logger.info(f'🧠 Запрос от {message.author.name}: {message.content[:50]}...')

                history = conversation_history[message.author.id]
                history.append({"role": "user", "content": message.content})

                if len(history) > 10:
                    history = history[-10:]
                    conversation_history[message.author.id] = history

                prompt = ""
                for msg in history:
                    if msg["role"] == "user":
                        prompt += f"user: {msg['content']}\n"
                    else:
                        prompt += f"assistant: {msg['content']}\n"
                prompt += "assistant: "

                full_prompt = f"<|start_header_id|>system<|end_header_id|>\n\n{system_prompt}<|eot_id|><|start_header_id|>user<|end_header_id|>\n\n{prompt}<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n"

                ai_answer = await generate_response_async(full_prompt)

                end_time = datetime.now()
                response_time = (end_time - start_time).total_seconds()

                chat_stats[message.author.id]["requests"] += 1
                chat_stats[message.author.id]["total_time"] += response_time

                if ai_answer and len(ai_answer.strip()) > 0:
                    conversation_history[message.author.id].append({"role": "assistant", "content": ai_answer})
                    await safe_reply(message, ai_answer)
                else:
                    await safe_reply(message, "Не могу ответить на этот вопрос.")

                logger.info(f'✅ Ответ отправлен {message.author.name} за {response_time:.2f} сек')

            except Exception as e:
                logger.error(f'❌ Ошибка в on_message: {e}')
                await safe_reply(message, f"❌ Ошибка: {str(e)[:100]}")

    await bot.process_commands(message)


@bot.event
async def on_reaction_add(reaction, user):
    if user.bot:
        return

    if reaction.message.id in active_polls:
        poll_data = active_polls[reaction.message.id]

        emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"]

        if str(reaction.emoji) not in poll_data["emojis"]:
            await reaction.remove(user)
            return

        option_index = poll_data["emojis"].index(str(reaction.emoji))

        if user.id in poll_data["voted"]:
            await reaction.remove(user)
            return

        poll_data["voted"].append(user.id)
        poll_data["votes"][option_index] += 1

        embed = discord.Embed(title=f"📊 Опрос: {poll_data['question']}", color=0x00ff00)
        embed.set_footer(text=f"Создал {poll_data['author']} | Всего голосов: {len(poll_data['voted'])}")

        for i, option in enumerate(poll_data["options"]):
            votes = poll_data["votes"][i]
            embed.add_field(name=f"{poll_data['emojis'][i]} {option}", value=f"{votes} голосов", inline=False)

        await reaction.message.edit(embed=embed)

@bot.event
async def on_reaction_remove(reaction, user):
    if user.bot:
        return

    if reaction.message.id in active_polls:
        poll_data = active_polls[reaction.message.id]

        if str(reaction.emoji) not in poll_data["emojis"]:
            return

        option_index = poll_data["emojis"].index(str(reaction.emoji))

        if user.id in poll_data["voted"]:
            poll_data["voted"].remove(user.id)
            if poll_data["votes"][option_index] > 0:
                poll_data["votes"][option_index] -= 1

        embed = discord.Embed(title=f"📊 Опрос: {poll_data['question']}", color=0x00ff00)
        embed.set_footer(text=f"Создал {poll_data['author']} | Всего голосов: {len(poll_data['voted'])}")

        for i, option in enumerate(poll_data["options"]):
            votes = poll_data["votes"][i]
            embed.add_field(name=f"{poll_data['emojis'][i]} {option}", value=f"{votes} голосов", inline=False)

        await reaction.message.edit(embed=embed)


@bot.event
async def on_message_delete(message):
    if message.author != bot.user:
        logger.warning(f'🗑️ Удалено: {message.author}: "{message.content}"')


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ У вас недостаточно прав.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("❌ Пропущен аргумент.")
    else:
        logger.error(f'Ошибка команды: {error}')
        await ctx.send("❌ Произошла ошибка.")


@bot.command(name='chat_stats')
async def chat_stats_command(ctx, member: discord.Member = None):
    if not member:
        member = ctx.author

    stats = chat_stats.get(member.id, {"requests": 0, "total_time": 0})
    requests = stats["requests"]
    total_time = stats["total_time"]

    if requests == 0:
        avg_time = 0
    else:
        avg_time = total_time / requests

    embed = discord.Embed(title=f"📊 Статистика чата для {member.name}", color=0x00ff00)
    embed.add_field(name="Всего запросов", value=requests, inline=True)
    embed.add_field(name="Среднее время ответа", value=f"{avg_time:.2f} сек", inline=True)
    embed.add_field(name="Общее время", value=f"{total_time:.2f} сек", inline=True)
    await ctx.send(embed=embed)


@bot.command(name='warn')
@commands.has_permissions(kick_members=True)
async def warn_user(ctx, member: discord.Member, *, reason="Нет причины"):
    warn_id = len(warns[member.id]) + 1
    warns[member.id].append({
        "id": warn_id,
        "reason": reason,
        "mod": ctx.author.name,
        "time": ctx.message.created_at.strftime("%Y-%m-%d %H:%M:%S")
    })
    await ctx.send(f"⚠️ {member.mention} получил предупреждение #{warn_id}! Причина: {reason}")
    logger.info(f"⚠️ WARN: {ctx.author} выдал предупреждение {member} - {reason}")

"===============Команды==============="

@bot.command(name='warns')
async def show_warns(ctx, member: discord.Member = None):
    if not member:
        member = ctx.author

    user_warns = warns.get(member.id, [])
    if not user_warns:
        await ctx.send(f"✅ {member.mention} не имеет предупреждений")
    else:
        embed = discord.Embed(title=f"⚠️ Предупреждения для {member.name}", color=0xffa500)
        embed.set_footer(text=f"Всего предупреждений: {len(user_warns)}")

        for w in user_warns[-10:]:
            embed.add_field(
                name=f"Предупреждение #{w['id']}",
                value=f"Причина: {w['reason']}\nМодератор: {w['mod']}\nДата: {w['time']}",
                inline=False
            )
        await ctx.send(embed=embed)


@bot.command(name='clear_warns')
@commands.has_permissions(kick_members=True)
async def clear_warns(ctx, member: discord.Member):
    if member.id in warns:
        warns[member.id] = []
        await ctx.send(f"✅ Все предупреждения для {member.mention} сброшены!")
        logger.info(f"🗑️ CLEAR_WARNS: {ctx.author} сбросил предупреждения {member}")
    else:
        await ctx.send(f"❌ У {member.mention} нет предупреждений")


@bot.command(name='slowmode')
@commands.has_permissions(manage_channels=True)
async def set_slowmode(ctx, seconds: int):
    if seconds < 0 or seconds > 21600:
        await ctx.send("❌ Slowmode должен быть от 0 до 21600 секунд (6 часов)")
        return

    await ctx.channel.edit(slowmode_delay=seconds)

    if seconds == 0:
        await ctx.send(f"✅ Slowmode отключен в канале {ctx.channel.mention}")
    else:
        await ctx.send(f"✅ Slowmode установлен на {seconds} секунд в канале {ctx.channel.mention}")
    logger.info(f"🐢 SLOWMODE: {ctx.author} установил {seconds} сек в {ctx.channel}")

@bot.command(name='help')
async def custom_help(ctx, category: str = None):
    if category:
        category = category.lower()
        if category == "ai":
            embed = discord.Embed(
                title="🤖 AI команды",
                description="Команды для общения с искусственным интеллектом",
                color=discord.Color.blue()
            )
            embed.add_field(name="`!reset`", value="Сбросить контекст диалога", inline=False)
            embed.add_field(name="`!chat_stats [@user]`", value="Показать статистику общения с AI", inline=False)
            embed.add_field(name="`!model_info`", value="Информация о текущей модели", inline=False)
            embed.add_field(name="`!stats`", value="Общая статистика бота", inline=False)
            embed.set_footer(text="💡 Просто напиши сообщение в AI-канале, чтобы поговорить с ботом!")

        elif category == "moderation":
            embed = discord.Embed(
                title="🛡️ Команды модерации",
                description="Требуют соответствующих прав на сервере",
                color=discord.Color.red()
            )
            embed.add_field(name="`!kick @user [причина]`", value="Выгнать участника с сервера", inline=False)
            embed.add_field(name="`!ban @user [причина]`", value="Заблокировать участника", inline=False)
            embed.add_field(name="`!clear [1-100]`", value="Очистить указанное количество сообщений", inline=False)
            embed.add_field(name="`!mute @user [причина]`", value="Заглушить участника", inline=False)
            embed.add_field(name="`!unmute @user`", value="Снять заглушение", inline=False)
            embed.add_field(name="`!slowmode [секунды]`", value="Установить режим медленного чата (0-21600)",
                            inline=False)

        elif category == "warnings":
            embed = discord.Embed(
                title="⚠️ Система предупреждений",
                description="Управление предупреждениями участников",
                color=discord.Color.orange()
            )
            embed.add_field(name="`!warn @user [причина]`", value="Выдать предупреждение (требует Kick Members)",
                            inline=False)
            embed.add_field(name="`!warns [@user]`", value="Показать предупреждения участника", inline=False)
            embed.add_field(name="`!clear_warns @user`", value="Сбросить все предупреждения", inline=False)

        elif category == "utils":
            embed = discord.Embed(
                title="🎲 Утилиты",
                description="Полезные команды для всех участников",
                color=discord.Color.green()
            )
            embed.add_field(name="`!poll вопрос | вариант1 | вариант2 ...`", value="Создать опрос (до 9 вариантов)",
                            inline=False)
            embed.add_field(name="`!roll [максимум]`", value="Случайное число от 1 до указанного (по умолч. 100)",
                            inline=False)
            embed.add_field(name="`!coinflip`", value="Подбросить монетку", inline=False)
            embed.add_field(name="`!remind [время] [сообщение]`", value="Установить напоминание (30s,5m,2h,1d)",
                            inline=False)
            embed.add_field(name="`!reminders`", value="Показать активные напоминания", inline=False)

        elif category == "info":
            embed = discord.Embed(
                title="ℹ️ Информационные команды",
                description="Команды для проверки статуса",
                color=discord.Color.purple()
            )
            embed.add_field(name="`!ping`", value="Проверить задержку бота", inline=False)
            embed.add_field(name="`!status`", value="Статус AI модели", inline=False)
            embed.add_field(name="`!test`", value="Проверка работоспособности", inline=False)

        else:
            await ctx.send(
                f"❌ Неизвестная категория: `{category}`. Доступные: `ai`, `moderation`, `warnings`, `utils`, `info`")
            return

        await ctx.send(embed=embed)
        return

    embed = discord.Embed(
        title="🤖 Помощь по командам бота",
        description="Используйте `!help [категория]` для подробной информации\n\n**Доступные категории:**",
        color=discord.Color.blue()
    )
    embed.add_field(name="🤖 AI", value="`!help ai`\nКоманды для общения с ИИ", inline=True)
    embed.add_field(name="🛡️ Модерация", value="`!help moderation`\nКоманды для модераторов", inline=True)
    embed.add_field(name="⚠️ Предупреждения", value="`!help warnings`\nСистема предупреждений", inline=True)
    embed.add_field(name="🎲 Утилиты", value="`!help utils`\nОпросы, напоминания, игры", inline=True)
    embed.add_field(name="ℹ️ Информация", value="`!help info`\nСтатус и проверка бота", inline=True)
    embed.set_footer(text="💡 Просто напиши сообщение в AI-канале, чтобы поговорить со мной!")

    await ctx.send(embed=embed)
    logger.info(f'📚 HELP: {ctx.author} запросил справку')


@bot.command(name='poll')
async def create_poll(ctx, question, *options):
    if len(options) > 9:
        await ctx.send("❌ Максимум 9 вариантов ответа")
        return
    if len(options) < 2:
        await ctx.send("❌ Нужно минимум 2 варианта ответа")
        return

    emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"]
    poll_emojis = emojis[:len(options)]

    embed = discord.Embed(title=f"📊 Опрос: {question}", color=0x00ff00)
    embed.set_footer(text=f"Создал {ctx.author.name} | Всего голосов: 0")

    for i, option in enumerate(options):
        embed.add_field(name=f"{poll_emojis[i]} {option}", value="0 голосов", inline=False)

    msg = await ctx.send(embed=embed)

    for emoji in poll_emojis:
        await msg.add_reaction(emoji)

    active_polls[msg.id] = {
        "question": question,
        "options": list(options),
        "votes": [0] * len(options),
        "emojis": poll_emojis,
        "voted": [],
        "author": ctx.author.name,
        "channel_id": ctx.channel.id
    }

    logger.info(f"📊 POLL: {ctx.author} создал опрос в {ctx.channel}")


@bot.command(name='roll')
async def roll(ctx, max_num: int = 100):
    if max_num < 2:
        await ctx.send("❌ Максимальное число должно быть больше 1")
        return

    result = random.randint(1, max_num)
    await ctx.send(f"🎲 {ctx.author.mention} выбросил **{result}** из {max_num}")
    logger.info(f"🎲 ROLL: {ctx.author} выбросил {result} из {max_num}")


@bot.command(name='coinflip')
async def coinflip(ctx):
    result = random.choice(["Орёл 🦅", "Решка 💰"])
    await ctx.send(f"🪙 {ctx.author.mention} выпал: **{result}**")
    logger.info(f"🪙 COINFLIP: {ctx.author} выпал {result}")


@bot.command(name='remind')
async def remind_me(ctx, time_str: str, *, reminder):
    try:
        if time_str.endswith('s'):
            seconds = int(time_str[:-1])
        elif time_str.endswith('m'):
            seconds = int(time_str[:-1]) * 60
        elif time_str.endswith('h'):
            seconds = int(time_str[:-1]) * 3600
        elif time_str.endswith('d'):
            seconds = int(time_str[:-1]) * 86400
        else:
            seconds = int(time_str)

        if seconds < 1:
            await ctx.send("❌ Время должно быть больше 0 секунд")
            return
        if seconds > 86400:
            await ctx.send("❌ Нельзя установить напоминание более чем на 24 часа")
            return

        remind_time = datetime.now() + timedelta(seconds=seconds)
        reminders[ctx.author.id] = {"reminder": reminder, "time": remind_time}

        await ctx.send(f"⏰ {ctx.author.mention} Напомню через **{time_str}**: \"{reminder}\"")

        await asyncio.sleep(seconds)

        if ctx.author.id in reminders and reminders[ctx.author.id]["reminder"] == reminder:
            await ctx.send(f"🔔 {ctx.author.mention} **Напоминание:** {reminder}")
            del reminders[ctx.author.id]
            logger.info(f"🔔 REMIND: Напоминание для {ctx.author} сработало")

    except ValueError:
        await ctx.send("❌ Неверный формат времени. Примеры: `30s`, `5m`, `2h`, `1d` или просто число в секундах")


@bot.command(name='reminders')
async def list_reminders(ctx):
    if ctx.author.id in reminders:
        remind_time = reminders[ctx.author.id]["time"]
        remaining = (remind_time - datetime.now()).total_seconds()

        if remaining > 0:
            if remaining < 60:
                time_str = f"{int(remaining)} секунд"
            elif remaining < 3600:
                time_str = f"{int(remaining / 60)} минут"
            else:
                time_str = f"{int(remaining / 3600)} часов"

            await ctx.send(
                f"⏰ {ctx.author.mention} У вас активное напоминание:\n\"{reminders[ctx.author.id]['reminder']}\"\nОсталось: {time_str}")
        else:
            del reminders[ctx.author.id]
            await ctx.send(f"✅ {ctx.author.mention} У вас нет активных напоминаний")
    else:
        await ctx.send(f"✅ {ctx.author.mention} У вас нет активных напоминаний")


@bot.command(name='model_info')
async def model_info(ctx):
    if not LLAMA_AVAILABLE:
        await ctx.send("❌ Библиотека llama-cpp-python не установлена")
        return

    if llm:
        info = f"""
**🧠 Информация о модели:**
• Тип: Saiga-Llama-3-8B (Q4_K_M)
• Контекст: 4096 токенов
• Режим: CPU (2 потока)
• Статус: ✅ Загружена
        """
        await ctx.send(info)
    else:
        await ctx.send("⚠️ Модель еще загружается или не установлена. Подождите немного.")


@bot.command(name='stats')
async def bot_stats(ctx):
    embed = discord.Embed(title="📊 Статистика бота", color=0x00ff00)
    embed.add_field(name="Модель", value="Saiga-Llama-3-8B", inline=True)
    embed.add_field(name="Статус", value="✅ Активна" if llm else "⏳ Загружается...", inline=True)
    embed.add_field(name="Активных диалогов", value=len(conversation_history), inline=True)
    embed.add_field(name="Библиотека llama", value="✅ Установлена" if LLAMA_AVAILABLE else "❌ Не установлена",
                    inline=True)
    embed.add_field(name="Активных напоминаний", value=len(reminders), inline=True)
    embed.add_field(name="Всего предупреждений", value=sum(len(w) for w in warns.values()), inline=True)
    await ctx.send(embed=embed)


@bot.command(name='reset')
async def reset_context(ctx):
    conversation_history[ctx.author.id] = []
    await ctx.send("🔄 Контекст диалога сброшен!")
    logger.info(f"Сброс контекста для {ctx.author}")


@bot.command(name='test')
async def test_command(ctx):
    await ctx.send("✅ Бот работает!")
    await ctx.send(f"📊 Статус: Модель {'загружена' if llm else 'загружается'}")
    await ctx.send(f"📦 Библиотека: {'✅' if LLAMA_AVAILABLE else '❌'}")
    logger.info(f"Тестовая команда от {ctx.author}")


@bot.command(name='clear_history')
@commands.has_permissions(administrator=True)
async def clear_history(ctx):
    conversation_history.clear()
    await ctx.send("🗑️ Вся история диалогов очищена!")
    logger.info(f"История очищена админом {ctx.author}")


@bot.command(name='kick')
@commands.has_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason="Не указана"):
    try:
        await member.kick(reason=reason)
        await ctx.send(f'✅ {member.mention} кикнут. Причина: {reason}')
        logger.info(f'👢 KICK: {ctx.author} кикнул {member}')
    except discord.Forbidden:
        await ctx.send("❌ Нет прав.")


@bot.command(name='ban')
@commands.has_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason="Не указана"):
    try:
        await member.ban(reason=reason)
        await ctx.send(f'✅ {member.mention} забанен. Причина: {reason}')
        logger.info(f'🔨 BAN: {ctx.author} забанил {member}')
    except discord.Forbidden:
        await ctx.send("❌ Нет прав.")


@bot.command(name='clear')
@commands.has_permissions(manage_messages=True)
async def clear(ctx, amount: int):
    if amount < 1 or amount > 100:
        await ctx.send("❌ От 1 до 100.")
        return
    deleted = await ctx.channel.purge(limit=amount + 1)
    msg = await ctx.send(f'✅ Удалено {len(deleted) - 1} сообщений.')
    await msg.delete(delay=3)
    logger.info(f'🧹 CLEAR: {ctx.author} очистил {len(deleted) - 1} сообщений')


@bot.command(name='mute')
@commands.has_permissions(manage_roles=True)
async def mute(ctx, member: discord.Member, *, reason="Не указана"):
    muted_role = discord.utils.get(ctx.guild.roles, name="Заглушен")
    if not muted_role:
        muted_role = await ctx.guild.create_role(name="Заглушен")
        for channel in ctx.guild.channels:
            await channel.set_permissions(muted_role, send_messages=False)
    await member.add_roles(muted_role, reason=reason)
    await ctx.send(f'🔇 {member.mention} заглушен.')
    logger.info(f'🔇 MUTE: {ctx.author} заглушил {member}')


@bot.command(name='unmute')
@commands.has_permissions(manage_roles=True)
async def unmute(ctx, member: discord.Member):
    muted_role = discord.utils.get(ctx.guild.roles, name="Заглушен")
    if muted_role and muted_role in member.roles:
        await member.remove_roles(muted_role)
        await ctx.send(f'🔊 {member.mention} разглушен.')
    else:
        await ctx.send("❌ Пользователь не заглушен.")


@bot.command(name='ping')
async def ping(ctx):
    latency = round(bot.latency * 1000)
    await ctx.send(f'{latency} мс')
    logger.info(f'📊 PING: {latency} мс')


@bot.command(name='status')
async def ai_status(ctx):
    if not LLAMA_AVAILABLE:
        await ctx.send("❌ **AI статус:** Библиотека не установлена!\nУстановите: `pip install llama-cpp-python`")
    elif llm:
        await ctx.send(f"🧠 **AI статус:** ✅ Локальная модель активна!")
    else:
        await ctx.send("⚠️ **AI статус:** ⏳ Модель загружается... Подождите немного.")


if __name__ == "__main__":
    print("=" * 50)
    print("🤖 ЗАПУСК DISCORD БОТА")
    print("=" * 50)

    if not TOKEN:
        logger.error("❌ DISCORD_TOKEN не найден в .env файле!")
        print("\n📝 Создайте файл .env в папке с ботом и добавьте:")
        print("DISCORD_TOKEN=ваш_токен")
        print("AI_CHANNEL_ID=123456789")
        exit(1)

    if AI_CHANNEL_ID == 0:
        logger.warning("⚠️ AI_CHANNEL_ID не указан в .env файле!")

    if not LLAMA_AVAILABLE:
        print("\n⚠️ ВНИМАНИЕ: Библиотека llama-cpp-python не установлена!")
        print("▶️ Выполните в терминале: pip install llama-cpp-python")
        print("▶️ Или: python -m pip install llama-cpp-python")

    try:
        bot.run(TOKEN)
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")
    except Exception as e:
        logger.error(f"Критическая ошибка: {e}")
    finally:
        executor.shutdown(wait=True)
        logger.info("Бот завершил работу")