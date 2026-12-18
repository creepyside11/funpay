FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py funpay_lot_forms.py lot_translation.py ai_plugin_builder.py miniapp_controls.py miniapp_sharing.py miniapp_quick_replies.py miniapp_profiles.py miniapp_team_orders.py miniapp_plugin_pins.py miniapp_catalog.py miniapp_agent.py miniapp_agent_actions.py funpay_chat_notifications.py miniapp_server.py run_bot.py plugin_system.py playerok_plugin_system.py telethon_plugin.py cardinal.py \
    PLUGIN_DEVELOPMENT.md PLAYEROK_PLUGIN_DEVELOPMENT.md ./
COPY FunPayAPI ./FunPayAPI
COPY playerokapi ./playerokapi
COPY ready_plugins ./ready_plugins
COPY telebot ./telebot
COPY tg_bot ./tg_bot
COPY miniapp ./miniapp

EXPOSE 3000

RUN useradd --create-home --uid 10001 botuser && chown -R botuser:botuser /app
RUN mkdir -p /app/plugins_runtime && chown botuser:botuser /app/plugins_runtime
USER botuser

CMD ["python", "run_bot.py"]
