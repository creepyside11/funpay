from bs4 import BeautifulSoup
from FunPayAPI.account import Account
from FunPayAPI.common.chat_media import extract_chat_image, safe_chat_image
from miniapp_server import message_data


def test_history_lazy_image_with_caption():
    body = ('<div class="chat-msg-body"><div class="chat-msg-text">Чек</div>'
            '<a class="chat-img-link" href="#preview"><img alt="photo.png" '
            'data-original="//funpaycdn.com/photo.png" data-src="/file/chat/thumb.png" '
            'src="data:image/png;base64,AAAA"></a></div>')
    account = Account("unused")
    account.id, account.username = 5, "Seller"
    message, = account._Account__parse_messages(
        [{"id": 42, "author": 9, "html": body}], 1, 9, "Buyer", is_private=True
    )
    result = message_data(message, 5)
    assert result["text"] == "Чек"
    assert result["image"] == "https://funpaycdn.com/photo.png"
    assert result["image_alternates"] == ["https://funpay.com/file/chat/thumb.png"]
    assert result["has_image"] is True


def test_media_ignores_emoji_and_rejects_untrusted_hosts():
    make = lambda markup: BeautifulSoup(markup, "lxml")
    assert extract_chat_image(make('<div class="chat-msg-body"><img class="emoji" src="/assets/emoji/smile.png"></div>')) == ((), None, False)
    assert extract_chat_image(make('<a class="chat-img-link" href="https://funpay.com.example.org/f.png"></a>')) == ((), None, True)
    assert safe_chat_image("https://x@funpay.com/secret.png") is None
    assert safe_chat_image("https://funpay.com:8443/path") is None


def test_real_avatar_host_is_accepted_only_for_avatar_paths():
    from FunPayAPI.common.chat_media import extract_avatar, safe_avatar

    markup = ('<div class="avatar-photo" style="background-image:url(/img/layout/avatar.png)"></div>'
              '<picture class="chat-avatar"><source data-srcset="//sfunpay.com/s/avatar/xy/zz/person.jpg 2x">'
              '<img src="/img/layout/avatar.png"></picture>')
    custom = "https://sfunpay.com/s/avatar/xy/zz/person.jpg"
    assert extract_avatar(BeautifulSoup(markup, "lxml")) == custom
    assert safe_chat_image(custom) is None
    assert safe_avatar("https://sfunpay.com/s/file/person.jpg") is None
    assert safe_avatar("https://sfunpay.com.evil.example/s/avatar/person.jpg") is None
    assert safe_avatar("https://other.sfunpay.com/s/avatar/person.jpg") is None
    assert safe_avatar("https://x@sfunpay.com/s/avatar/person.jpg") is None
    assert safe_avatar("https://sfunpay.com/s/avatar/../person.jpg") is None


def test_incoming_photo_from_funpay_chat_cdn_with_caption():
    body = ('<div class="chat-msg-body"><div class="chat-msg-text">Скриншот</div>'
            '<a class="chat-img-link" href="//sfunpay.com/s/chat/zb/wl/example.jpg">'
            '<img src="https://sfunpay.com/s/chat/zb/wl/preview.webp" alt="photo.jpg"></a></div>')
    account = Account("unused")
    account.id, account.username = 5, "Seller"
    msg, = account._Account__parse_messages(
        [{"id": 42, "author": 9, "html": body}], 1, 9, "Buyer", is_private=True
    )
    result = message_data(msg, 5)
    assert result["image"] == "https://sfunpay.com/s/chat/zb/wl/example.jpg"
    assert result["image_alternates"] == ["https://sfunpay.com/s/chat/zb/wl/preview.webp"]
    assert result["has_image"] and not result["mine"]
    assert result["text"] == "Скриншот"


def test_attachment_cdn_does_not_authorize_other_paths_or_sites():
    from FunPayAPI.common.chat_media import safe_avatar, text_chat_image
    approved = "https://sfunpay.com/s/chat/a/b/image.webp"
    assert text_chat_image(approved) == approved
    assert safe_avatar(approved) is None
    for url in (
        "https://sfunpay.com/s/chat/../avatar/image.jpg",
        "https://sfunpay.com/s/chat/%2e%2e/avatar/image.jpg",
        "https://sfunpay.com/s/chat/file.svg",
        "https://sfunpay.com/s/files/image.webp",
        "https://sfunpay.com.example.org/s/chat/image.webp",
        "https://lookalike.sfunpay.com/s/chat/image.webp",
        "https://evil@sfunpay.com/s/chat/image.webp",
        "https://sfunpay.com:8443/s/chat/image.webp",
        "http://sfunpay.com/s/chat/image.webp",
    ):
        assert safe_chat_image(url) is None, url


def test_miniapp_csp_allows_the_exact_attachment_path():
    import asyncio
    from types import SimpleNamespace
    from aiohttp import ClientSession
    from miniapp_server import start_dashboard

    async def run():
        db = SimpleNamespace()
        runner = await start_dashboard("0:test", db, SimpleNamespace(db=db, secrets=None), 0)
        try:
            port = runner.addresses[0][1]
            async with ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{port}/miniapp/") as response:
                    assert response.status == 200
                    policy = response.headers["Content-Security-Policy"]
                    sources = next(part.split() for part in policy.split(";") if part.strip().startswith("img-src "))
                    assert "https://sfunpay.com/s/chat/" in sources
                    assert "https://sfunpay.com/s/avatar/" in sources
                    assert "https://sfunpay.com" not in sources
        finally:
            await runner.cleanup()

    asyncio.run(run())
