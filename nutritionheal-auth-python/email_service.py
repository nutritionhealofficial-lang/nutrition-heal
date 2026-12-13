import smtplib
import ssl
from email.message import EmailMessage

import config


class EmailError(Exception):
    """Raised when the email could not be sent."""


def _otp_content(otp: str, purpose: str):
    title = "Verify your email" if purpose == "signup" else "Reset your password"
    minutes = config.OTP_EXPIRY_MINUTES
    subject = f"NutritionHeal - {title}"
    text = f"Your NutritionHeal OTP is {otp}. It is valid for {minutes} minutes. Do not share it with anyone."
    html = f"""
    <div style="font-family:Arial,sans-serif;max-width:420px;margin:auto;padding:24px;border:1px solid #e0e0e0;border-radius:12px">
      <h2 style="color:#1b7f1b;margin:0 0 8px">NutritionHeal</h2>
      <p style="margin:0 0 16px;color:#333">{title}</p>
      <p style="margin:0 0 8px;color:#333">Your OTP is:</p>
      <div style="font-size:32px;font-weight:bold;letter-spacing:8px;color:#1b7f1b;margin-bottom:16px">{otp}</div>
      <p style="color:#666;font-size:13px">Valid for {minutes} minutes. Do not share this OTP with anyone.</p>
    </div>"""
    return subject, text, html


def send_email(to: str, subject: str, text: str, html: str) -> None:
    if not config.SMTP_USER or not config.SMTP_PASS:
        if config.DEV_PRINT_OTP:
            print("\n====== EMAIL (testing mode, SMTP not configured) ======")
            print("To     :", to)
            print("Subject:", subject)
            print("Message:", text)
            print("=======================================================\n")
            return
        raise EmailError("Email service is not configured. Set SMTP_USER and SMTP_PASS in the .env file.")

    msg = EmailMessage()
    msg["From"] = config.EMAIL_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")

    context = ssl.create_default_context()
    try:
        if config.SMTP_PORT == 465:
            with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=context, timeout=20) as server:
                server.login(config.SMTP_USER, config.SMTP_PASS)
                server.send_message(msg)
        else:
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(config.SMTP_USER, config.SMTP_PASS)
                server.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        print("EMAIL ERROR (login failed). Check SMTP_USER and the Gmail App Password:", e)
        raise EmailError("Could not send OTP email (email login failed). Please contact support.")
    except (smtplib.SMTPException, OSError) as e:
        print("EMAIL ERROR:", e)
        raise EmailError("Could not send OTP email. Please try again.")


def send_otp_email(to: str, otp: str, purpose: str) -> None:
    subject, text, html = _otp_content(otp, purpose)
    send_email(to, subject, text, html)
