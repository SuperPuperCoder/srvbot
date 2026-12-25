"""Клиент API нейросети: официальный SDK Anthropic с адресом, ключом и моделью из config.env."""
import logging
import threading

from ..config import AI_KEY, AI_MODEL, AI_TIMEOUT, AI_URL, redact

log = logging.getLogger("srvbot")

MAX_TOKENS = 16000
HIST_MESSAGES = 20
HIST_CHARS = 60_000
SYSTEM = (
    "Ты помощник администратора Linux-сервера в Telegram-боте. Отвечай на языке вопроса, коротко и по делу, "
    "обычным текстом без Markdown-разметки. Доступа к серверу у тебя нет: команды выполняет сам пользователь, "
    "поэтому не утверждай, что что-то проверил или запустил. Перед командой, которая может удалить данные "
    "или закрыть доступ к серверу, прямо предупреди об этом.")

_client = None
_lock = threading.Lock()


class AIError(Exception):
    """Понятная пользователю причина, почему ответа нет."""


def enabled():
    return bool(AI_KEY and AI_URL)


def _get_client():
    global _client
    try:
        import anthropic
    except ImportError:
        raise AIError("на сервере не установлена библиотека anthropic — запусти bash inst.sh update --force") from None
    with _lock:
        if _client is None:
            # Прокси ждут ключ кто в x-api-key, кто в Authorization — чужому адресу отправляем оба заголовка.
            # Указать нужно оба: при своём Authorization SDK сам x-api-key не добавляет.
            extra = {} if AI_URL == "https://api.anthropic.com" else \
                {"x-api-key": AI_KEY, "Authorization": f"Bearer {AI_KEY}"}
            _client = anthropic.Anthropic(api_key=AI_KEY, base_url=AI_URL, timeout=AI_TIMEOUT, max_retries=1,
                                          default_headers=extra)
    return anthropic, _client


def trim(history):
    """Последние сообщения в пределах лимитов; первым всегда идёт вопрос пользователя."""
    out, size = [], 0
    for m in reversed(history):
        size += len(m["content"])
        if out and (len(out) >= HIST_MESSAGES or size > HIST_CHARS):
            break
        out.append(m)
    out.reverse()
    while len(out) > 1 and out[0]["role"] != "user":
        out.pop(0)
    return out


def _read(resp):
    """Текст из ответа. Прокси может вернуть что угодно, поэтому структуру проверяем."""
    blocks = getattr(resp, "content", None)
    if not isinstance(blocks, list):
        raise AIError("API вернул ответ в неожиданном формате — проверь AI_BASE_URL")
    if getattr(resp, "stop_reason", None) == "refusal":
        raise AIError("модель отказалась отвечать на этот вопрос")
    text = "".join(t for b in blocks if getattr(b, "type", "") == "text"
                   and isinstance(t := getattr(b, "text", None), str)).strip()
    if not text:
        raise AIError("модель вернула пустой ответ")
    if resp.stop_reason == "max_tokens":
        text += "\n\n… ответ обрезан: достигнут лимит длины"
    return text


def ask(history):
    """История [{"role", "content"}] → текст ответа. Любая неудача — AIError."""
    if not enabled():
        raise AIError("ИИ не настроен")
    sdk, client = _get_client()
    try:
        resp = client.messages.create(model=AI_MODEL, max_tokens=MAX_TOKENS, system=SYSTEM, messages=trim(history))
    except sdk.AuthenticationError:
        raise AIError("API не принял ключ — задай другой: bash inst.sh ai") from None
    except sdk.PermissionDeniedError:
        raise AIError("у ключа нет доступа к этой модели") from None
    except sdk.NotFoundError:
        raise AIError(f"API не знает модель {AI_MODEL} или адрес неверный") from None
    except sdk.RateLimitError:
        raise AIError("превышен лимит запросов, попробуй чуть позже") from None
    except sdk.APITimeoutError:
        raise AIError(f"API не ответил за {AI_TIMEOUT} с") from None
    except sdk.APIStatusError as e:
        log.warning("ИИ: HTTP %s %s", e.status_code, redact(str(e))[:300])
        raise AIError(f"API вернул ошибку {e.status_code}: {redact(str(e.message))[:300]}") from None
    except sdk.APIConnectionError:
        raise AIError("нет связи с API") from None
    except (sdk.AnthropicError, ValueError) as e:   # ValueError — вместо JSON пришла, например, HTML-страница
        log.warning("ИИ: %s", redact(str(e))[:300])
        raise AIError("API вернул ответ, который не удалось разобрать") from None
    return _read(resp)
