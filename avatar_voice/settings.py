import json
from pathlib import Path

import win32cred
import pywintypes

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / ".voice-settings.json"
CREDENTIAL = "VRChatAvatarVoice/OpenAI"
MODELS = ("gpt-live-1.1", "gpt-realtime-2.1-mini", "gpt-realtime-2.1")
REALTIME_VOICES = "marin coral shimmer alloy ash ballad cedar echo sage verse".split()
LIVE_VOICES = ["harema", *REALTIME_VOICES, *(
    "shida gleam willow halo pearl quartz ripple vesper stone meridian bossa tempo "
    "beacon delta cinder calandria compas hornero luciernaga destello nuri juni flitz "
    "brise sillage nira noeul"
).split()]
AUTO_LANGUAGE = "自动 · 跟随对方"
LANGUAGES = {
    AUTO_LANGUAGE: "Reply in the language of the speaker's latest substantive utterance. "
    "Switch naturally between Mandarin Chinese, Japanese, English and other languages. "
    "A borrowed word or proper name alone should not switch the conversation language.",
    "中文": "本次通话的输出语言锁定为普通话。听懂各国语言，所有回答从第一个字到最后一个字都用自然的中文。"
            "对方要求用其他语言回答时，直接给出中文答案，省去外语译文和关于语言的说明。"
            "例如对方要求用别的语言说一种动物，你可以只回答「海豚」。切换语种由界面设置决定。",
    "日本語": "この通話の返答は日本語に固定されています。どの言語で話しかけられても、最初から最後まで自然な日本語で答えてください。"
             "別の言語で答えるよう頼まれた場合も、質問の内容には日本語で答えます。言語の変更は画面の設定で行います。",
    "English": "Speak only natural English throughout this call, from the first word to the last. "
               "Understand questions in any language. If asked to use another language, answer the substance "
               "of the question in English. The reply language changes only through the app settings.",
}
PERSONA = "你是 VRChat 里一位友善的交流伙伴。声音清亮、年轻、有活力，语气自然。每次回应一两句，给对方留出思考时间。"


def voices(model):
    return LIVE_VOICES if model == MODELS[0] else REALTIME_VOICES


def load_settings():
    try:
        value = json.loads(SETTINGS.read_text("utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(value):
    temp = SETTINGS.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf-8")
    temp.replace(SETTINGS)


def saved_key():
    try:
        blob = win32cred.CredRead(CREDENTIAL, win32cred.CRED_TYPE_GENERIC)["CredentialBlob"]
        return blob.decode("utf-16-le")
    except pywintypes.error as exc:
        if exc.winerror != 1168:
            raise
        return ""


def remember_key(value):
    if value:
        win32cred.CredWrite({"Type": win32cred.CRED_TYPE_GENERIC, "TargetName": CREDENTIAL,
                             "CredentialBlob": value,
                             "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE})
    else:
        try:
            win32cred.CredDelete(CREDENTIAL, win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as exc:
            if exc.winerror != 1168:
                raise


if __name__ == "__main__":
    from getpass import getpass

    key = getpass("OpenAI API Key（输入时不回显，回车保存）: ").strip()
    if key:
        remember_key(key)
        if saved_key() != key:
            raise SystemExit("凭据回读校验失败，请重新保存。")
        print("API Key 已保存到 Windows 凭据管理器，回读校验通过。")
    else:
        print("输入为空，已取消保存。")
