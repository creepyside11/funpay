from unittest.mock import Mock

import pytest

import miniapp_profiles as profiles

PUBLIC = """
<div class="profile-header">
    <div class="avatar-photo" style="background-image:url(https://sfunpay.com/s/avatar/p/photo.webp)"></div>
    <div class="profile"><h1><span class="mr4">Demo &lt;div&gt;</span>
        <span class="media-user-status">Онлайн</span>
        <small class="user-badges"><span class="label">поддержка</span></small>
    </h1></div>
    <div class="param-item"><h5>Дата регистрации</h5><div>1 января 2020<br>6 лет назад</div></div>
    <div class="param-item profile-header-col-rating"><div class="rating-value"><span class="big">4.8</span></div>
        <div class="rating-full-item5"><div class="rating-progress"><div style="width: 85%;"></div></div></div>
        <a href="https://funpay.com/users/2/#reviews">Всего 1 270 отзывов</a>
    </div>
</div>
<div class="profile-data-container">
  <div class="offer"><div class="offer-list-title-container"><h3>Steam</h3></div>
    <a class="tc-item" href="/lots/offer?id=123"><div class="tc-desc-text">Тест</div>
       <div class="tc-price">123 ₽</div><div class="tc-amount">5</div></a>
    <a class="tc-item" href="https://funpay.com.evil.example/lots/offer?id=456">Зло</a>
    <a class="tc-item" href="javascript:alert(1)">Зло</a>
  </div>
  <div class="dyn-table-body">
    <div class="review-container">
      <div class="review-item-rating"><div class="rating"><div class="rating5"></div></div></div>
      <div class="review-item-date">Сегодня</div><div class="review-item-detail">Steam, 123 ₽</div>
      <div class="review-item-text">Спасибо!</div><div class="review-item-reply-text">Пожалуйста!</div>
    </div>
  </div>
  <form class="dyn-table-form"><input name="continue" value="AbC/+_="></form>
</div><p>Unrelated personal data</p>
"""


def test_public_profile_projection():
    got = profiles.parse_profile(2, PUBLIC)
    assert got["id"] == "2" and got["name"] == "Demo <div>"
    assert got["status"] == "Онлайн"
    assert got["registration"] == "1 января 2020, 6 лет назад"
    assert got["badges"] == ["поддержка"]
    assert got["avatar"] == "https://sfunpay.com/s/avatar/p/photo.webp"
    assert got["rating"] == 4.8 and got["review_count"] == 1270 and got["breakdown"] == {"5": 85.0}
    assert got["lot_count"] == 1
    assert got["lots"] == [{"title":"Тест", "category":"Steam", "price":"123 ₽", "amount":"5",
                            "url":"https://funpay.com/lots/offer?id=123"}]
    assert got["reviews"] == [{"rating":5, "date":"Сегодня", "details":"Steam, 123 ₽",
                               "text":"Спасибо!", "reply":"Пожалуйста!"}]
    assert got["next_cursor"] == "AbC/+_="
    assert "Unrelated personal data" not in repr(got)
    with pytest.raises(ValueError):
        profiles.parse_profile(2, "<p>Profile not available</p>")


def test_peer_uses_chat_header_and_trusted_host_only():
    sample = '<div class="chat-header"><div class="media-user-name">{}</div></div>'
    assert profiles.profile_peer(sample.format('<a href="/users/98/">Buyer</a>')) == 98
    assert profiles.profile_peer(sample.format('<a href="https://other.invalid/users/98/">Buyer</a>')) is None
    assert profiles.profile_peer(sample.format('<a href="/users/98/">A</a><a href="/users/99/">B</a>')) is None
    assert profiles.profile_peer('<p><a href="/users/98/">Message text</a></p>') is None


def test_public_review_pagination_does_not_forward_account_headers(monkeypatch):
    html = Mock(return_value=PUBLIC)
    monkeypatch.setattr(profiles, "_public_html", html)
    data = profiles.read_profile(2, "AbC/+_=")
    html.assert_called_once_with("POST", "/users/reviews", data={"user_id":2, "continue":"AbC/+_=", "filter":""})
    assert data["reviews"][0]["rating"] == 5
    assert data["next_cursor"] is None
    with pytest.raises(ValueError):
        profiles.read_profile(2, "https://evil.example/redirect")
