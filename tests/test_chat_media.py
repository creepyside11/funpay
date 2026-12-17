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
