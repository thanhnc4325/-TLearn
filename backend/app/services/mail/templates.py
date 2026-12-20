"""Round 17: message templates (Vietnamese, plain text + minimal HTML). Values are escaped for HTML."""
from html import escape

from app.services.mail import MailMessage


def password_reset_message(*, to: str, full_name: str | None, reset_url: str, minutes: int) -> MailMessage:
    name = full_name or "bạn"
    text = (
        f"Xin chào {name},\n\n"
        "Chúng tôi nhận được yêu cầu đặt lại mật khẩu cho tài khoản TLearn của bạn.\n"
        f"Mở liên kết sau trong vòng {minutes} phút để đặt mật khẩu mới (liên kết chỉ dùng được một lần):\n\n"
        f"{reset_url}\n\n"
        "Nếu bạn không yêu cầu, hãy bỏ qua thư này; mật khẩu của bạn không thay đổi.\n"
        "Sau khi đặt lại, mọi phiên đăng nhập khác của bạn sẽ bị đăng xuất.\n\n"
        "TLearn"
    )
    html = (
        f"<p>Xin chào {escape(name)},</p>"
        "<p>Chúng tôi nhận được yêu cầu đặt lại mật khẩu cho tài khoản TLearn của bạn.</p>"
        f"<p>Mở liên kết sau trong vòng {minutes} phút để đặt mật khẩu mới (liên kết chỉ dùng được một lần):</p>"
        f'<p><a href="{escape(reset_url, quote=True)}">Đặt lại mật khẩu</a></p>'
        "<p>Nếu bạn không yêu cầu, hãy bỏ qua thư này; mật khẩu của bạn không thay đổi. "
        "Sau khi đặt lại, mọi phiên đăng nhập khác của bạn sẽ bị đăng xuất.</p><p>TLearn</p>"
    )
    return MailMessage(to=to, subject="TLearn: đặt lại mật khẩu", text=text, html=html, category="password_reset")
