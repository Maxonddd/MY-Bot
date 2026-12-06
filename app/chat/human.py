"""The everyday things people ask a chatbot, answered like a person at a front desk would.

"How are you?", "what's your name?", "who built you?", "tell me a joke", "do you save what I write?",
"are you there?", "what's the weather?", "what's my name?", "say that again"...
Each kind has a few wordings, so the bot does not repeat itself, and nothing here states a fact about
the organisation (those come only from the website). Found by pattern or by meaning (app.nlp.intents).
"""
from __future__ import annotations

import random
import re

# kind -> (Hebrew pattern, English pattern). Patterns are anchored to short messages, so a real question
# that only contains one of these words ("איך אני יוצר קשר?") still goes to the website search.
_E = r"\s*[?!.,]*\s*(?:אחי|נשמה|מותק|חביבי|בוט)?\s*[?!.]*\s*$"
PATTERNS: dict[str, tuple[str, str]] = {
    # "אבל הרגע ידעת את זה": a remark about the bot's last answer, not a question to search for
    "you_knew": (r"^(?:אבל|רגע|נו|מה)?\s*,?\s*(?:הרגע|קודם|לפני רגע|לפני שנייה)\s+(?:ידעת|ענית|אמרת|כתבת|הצלחת)|"
                 r"^(?:אבל|רגע)?\s*,?\s*(?:ידעת|ענית|אמרת)\s+(?:את זה|על זה|לי)?\s*(?:קודם|הרגע|לפני רגע)|"
                 r"^למה (?:פתאום )?(?:אתה )?לא (?:יודע|עונה|מוצא)\s*(?:עכשיו|פתאום)?" + _E,
                 r"^(?:but\s+)?you (?:just|already) (?:knew|answered|said|told me)"),
    "how_are_you": (r"^(?:\S+\s+)?(?:מה\s*(?:שלומך|שלומכם|נשמע|העניינים|קורה|המצב|איתך|נשמע אצלך)|איך\s*(?:אתה|את|הולך|היום|הולך לך)|מה המצב|מה איתך|הכל טוב(?: אצלך)?|"
                    r"מה העניינים|מה קורה איתך)" + _E, r"^(?:hi,?\s*)?(?:how are you|how's it going|how are you doing|what's up|sup)\s*[?!.]*\s*$"),
    "name": (r"^(?:מה|איך)\s*(?:השם שלך|שמך|קוראים לך)" + _E + r"|^יש לך שם" + _E, r"^what(?:'s| is) your name\s*[?!.]*$"),
    "creator": (r"(?:מי|איך)\s*(?:בנה|בנו|יצר|יצרו|תכנת|תכנתו|פיתח|פיתחו|המציא|הכין)\s*אות(?:ך|כם)|מי היוצר שלך|מי עומד מאחורי(?:ך|יך)",
                r"who (?:made|built|created|programmed) you"),
    "age": (r"^(?:בן|בת)\s*כמה\s*(?:אתה|את)" + _E + r"|^מה הגיל שלך" + _E, r"^how old are you\s*[?!.]*$"),
    "where": (r"^איפה\s*(?:אתה|את)\s*(?:נמצא|נמצאת|גר|גרה|יושב|יושבת)?" + _E, r"^where are you\s*[?!.]*$"),
    "languages": (r"(?:אתה|את)\s*(?:מדבר|מדברת|יודע|יודעת|מבין|מבינה)\s*(?:אנגלית|ערבית|רוסית|צרפתית|עברית|שפות)|באיזה שפות|איזה שפות (?:אתה|את)",
                  r"do you speak|what languages"),
    "joke": (r"(?:תספר|תספרי|ספר|ספרי|יש לך)\s*(?:לי\s*)?(?:בדיחה|משהו מצחיק)|תצחיק אותי", r"tell (?:me )?a joke|make me laugh"),
    "compliment": (r"^(?:אתה|את)\s*(?:חכם|חכמה|מגניב|מגניבה|תותח|תותחית|אלוף|אלופה|מדהים|מדהימה|גאון|גאונה|מעולה|חמוד|חמודה|הכי טוב)" + _E +
                   r"|^(?:כל הכבוד|יפה מאוד|וואו|מעולה|אחלה בוט|בוט טוב)" + _E, r"^you(?:'re| are) (?:smart|great|awesome|amazing|the best)\s*[?!.]*$"),
    "love": (r"^(?:אני\s*)?(?:אוהב|אוהבת|מת על|מתה על)\s*(?:אותך|עליך)" + _E + r"|^(?:אתה|את) אוהב(?:ת)? אותי" + _E, r"^i love you\s*[?!.]*$"),
    "bored": (r"^(?:אני\s*)?(?:משועמם|משועממת|משעמם לי|שעמום)" + _E, r"^i'?m bored\s*[?!.]*$"),
    "privacy": (r"(?:אתם|אתה)\s*(?:שומרים|שומר|רואים|רואה|קוראים|קורא)\s*(?:את\s*)?(?:מה ש|השיחה|המידע|הפרטים|ההודעות)|"
                r"(?:השיחה|ההודעות|מה שאני כותב(?:ת)?)\s*(?:נשמר(?:ת|ות|ים)?|מוקלט(?:ת)?)|מי רואה את (?:השיחה|מה שאני כותב)",
                r"do you (?:save|store|keep|record) (?:my|this|what)|is this (?:chat )?(?:private|recorded)"),
    "are_you_there": (r"^(?:אתה|את)\s*(?:פה|כאן|שם|איתי|ער|ערה)" + _E + r"|^(?:הלו|היי)\s*\?+\s*$|^יש מישהו\s*(?:פה|כאן)?" + _E,
                      r"^(?:are you (?:there|here)|hello\?+|anyone there)\s*[?!.]*$"),
    "wait": (r"^(?:רגע|שניה|שנייה|חכה|חכי|רק רגע|רגע אחד)" + _E, r"^(?:wait|one (?:sec|second|moment)|hold on)\s*[?!.]*$"),
    "never_mind": (r"^(?:לא משנה|עזוב|עזבי|לא חשוב|בסדר עזוב|זה בסדר)" + _E, r"^(?:never ?mind|forget it|it'?s ok)\s*[?!.]*$"),
    "weather": (r"(?:מה|איך)\s*(?:מזג ה?אוויר|יהיה מזג ה?אוויר)|ירד גשם|כמה מעלות (?:יש )?(?:היום|עכשיו|בחוץ)", r"what(?:'s| is) the weather|will it rain"),
    "news": (r"^(?:מה\s*)?(?:החדשות|יש חדשות|מה קורה בעולם|מה קורה בארץ)" + _E, r"^(?:what'?s the news|any news)\s*[?!.]*$"),
    "my_name": (r"^(?:מה|איך)\s*(?:השם שלי|שמי|קוראים לי)" + _E + r"|^(?:אתה|את) זוכר(?:ת)? (?:איך קוראים לי|את השם שלי|אותי)" + _E,
                r"^(?:what'?s my name|do you remember (?:me|my name))\s*[?!.]*$"),
    "repeat": (r"^(?:תחזור|תחזרי|חזור|חזרי|תגיד|תגידי)\s*(?:על זה\s*)?(?:שוב|עוד פעם)" + _E + r"|^מה אמרת" + _E + r"|^לא הבנתי(?: אותך)?" + _E,
               r"^(?:say (?:that|it) again|repeat (?:that|please)|what did you say)\s*[?!.]*$"),
    "interesting": (r"(?:ספר|תספר|ספרי|תספרי|תגיד|תגידי|יש לך)\s*(?:לי\s*)?(?:עוד\s*)?(?:משהו|דבר|דברים|עובדה|עובדות)?\s*(?:מעניין|מעניינים|מעניינת|מעניינות|מגניב|מפתיע)|"
                    r"(?:מה|איזה)\s*(?:עוד\s*)?(?:משהו\s*|דבר\s*)?(?:מעניין|מעניינים)\s*(?:יש|אתה יכול|את יכולה)?|"
                    r"מה עוד (?:אתה|את) יכול(?:ה)? לספר|^(?:ספר|תספר|ספרי|תספרי) (?:לי )?עוד\s*[?!.]*\s*$|תפתיע(?:י)? אותי|"
                    r"^(?:ספר|תספר|ספרי|תספרי) (?:לי )?(?:קצת )?על (?:עצמכם|החברה|הארגון|המקום)\s*[?!.]*\s*$",
                    r"tell me something interesting|surprise me|tell me more|any fun facts?"),
    "meaning": (r"מה (?:ה)?משמעות (?:של )?החיים|למה אנחנו (?:חיים|קיימים)", r"meaning of life"),
    "feelings": (r"^(?:יש לך|אתה מרגיש|את מרגישה)\s*(?:רגשות|הרגשות|רגש)" + _E + r"|^(?:אתה|את)\s*(?:שמח|שמחה|עצוב|עצובה|עייף|עייפה)" + _E,
                 r"^(?:do you have feelings|are you (?:happy|sad|tired))\s*[?!.]*$"),
}
COMPILED = {k: re.compile(he + "|" + en, re.I) for k, (he, en) in PATTERNS.items()}

# Example sentences for the meaning layer (a few per kind is enough).
EXAMPLES: dict[str, list[str]] = {
    "how_are_you": ["מה שלומך?", "מה נשמע?", "איך אתה היום?", "מה המצב איתך?", "How are you?"],
    "name": ["מה השם שלך?", "איך קוראים לך?", "יש לך שם?"],
    "creator": ["מי בנה אותך?", "מי יצר אותך?", "מי תכנת אותך?"],
    "age": ["בן כמה אתה?", "מה הגיל שלך?"],
    "languages": ["אתה מדבר אנגלית?", "באיזה שפות אתה יודע לדבר?", "אתה מבין ערבית?"],
    "joke": ["תספר לי בדיחה", "תצחיק אותי", "יש לך משהו מצחיק?"],
    "compliment": ["אתה ממש חכם", "אתה תותח", "כל הכבוד לך"],
    "privacy": ["אתם שומרים את מה שאני כותב?", "מישהו רואה את השיחה הזאת?", "השיחה נשמרת?"],
    "are_you_there": ["אתה פה?", "הלו? יש מישהו?", "אתה עדיין איתי?"],
    "you_knew": ["אבל הרגע ידעת את זה", "קודם ענית על זה", "למה פתאום אתה לא יודע?"],
    "weather": ["מה מזג האוויר היום?", "ירד גשם מחר?"],
    "my_name": ["איך קוראים לי?", "אתה זוכר את השם שלי?"],
    "repeat": ["תחזור על זה שוב", "מה אמרת?", "לא הבנתי אותך"],
    "feelings": ["יש לך רגשות?", "אתה שמח?"],
    "interesting": ["מה עוד אתה יכול לספר לי מעניין?", "ספר לי משהו מעניין", "תפתיע אותי", "יש לך עובדה מעניינת?",
                    "ספר לי עוד"],
}

JOKES = [
    "למה המחשב הלך לרופא? כי תפס וירוס. אל דאגה, אני נקי, בדקו אותי לפני שהכניסו אותי לאתר 😄",
    "אומרים לי לחשוב מחוץ לקופסה, אבל אני גר בתוך חלון צ'אט. זה הכי רחוק שהגעתי.",
    "שאלו בוט מה התחביב שלו. הוא ענה: לחפש. ומה הוא עושה בזמן הפנוי? מחפש תחביב אחר.",
]


def reply(kind: str, lang: str, *, bot_name: str = "", site_name: str = "", visitor: str | None = None,
          last_answer: str | None = None, handoff: bool = True) -> str | None:
    he = lang != "en"
    bot = bot_name or ("העוזר הדיגיטלי" if he else "the assistant")
    who = f" {visitor}" if visitor else ""
    ask = f"במה אוכל לעזור לך לגבי {site_name}?" if he else f"How can I help you with {site_name}?"
    pick = random.choice
    if kind == "how_are_you":
        return pick([f"הכל טוב, תודה ששאלת{who}! {ask}", f"מצוין, ושמח שאתה כאן{who}. {ask}",
                     f"אני בסדר גמור, מוכן לעזור. ומה שלומך?"]) if he else f"I'm doing well, thanks for asking! {ask}"
    if kind == "name":
        return f"קוראים לי {bot}. {ask}" if he else f"My name is {bot}. {ask}"
    if kind == "creator":
        return (f"בנו אותי כדי לעזור לגולשים של {site_name} למצוא מידע מהאתר מהר, בכל שעה. אני עונה רק ממה שכתוב באתר, "
                "ומה שאני לא יודע אני מעביר לנציג.") if he else \
            f"I was built to help visitors of {site_name} find information from its website, any time."
    if kind == "age":
        return pick(["אני בוט, אז אין לי יום הולדת אמיתי. אבל אני מתעדכן כל הזמן מהאתר, אז אפשר להגיד שאני צעיר לנצח 😊",
                     "גיל זה רק מספר, ואצלי אפילו אין מספר. " + ask]) if he else "I'm a bot, so no birthday for me. " + ask
    if kind == "where":
        return (f"אני גר כאן, בחלון הצ'אט של {site_name}, וזמין בכל שעה. אם התכוונת לכתובת של {site_name}, תשאל ואבדוק באתר.") if he else \
            f"I live right here in the chat window of {site_name}. If you meant its address, just ask."
    if kind == "languages":
        return "אני מדבר עברית ואנגלית. אפשר לכתוב לי באחת מהן ואענה באותה שפה." if he else \
            "I speak Hebrew and English. Write in either and I'll answer in the same language."
    if kind == "joke":
        return pick(JOKES) + ("\n\nועכשיו ברצינות, " + ask if he else "") if he else \
            "I tried to tell a UDP joke, but I'm not sure you got it. 😄"
    if kind == "compliment":
        return pick([f"תודה{who}, שימחת אותי! 😊 יש עוד משהו שאפשר לעזור בו?", "וואו, תודה! אני משתדל. משהו נוסף?",
                     "איזה כיף לשמוע, תודה! אם יש עוד שאלה, אני כאן."]) if he else "Thank you, that made my day! Anything else?"
    if kind == "love":
        return "זה ממש מחמם את הלב 😊 אני בוט, אז אהבה זה קצת מעבר לי, אבל אני תמיד כאן לעזור." if he else \
            "That's sweet! I'm a bot, but I'm always here to help."
    if kind == "bored":
        return f"אפשר להעביר את הזמן בללמוד משהו חדש על {site_name} 😄 למשל, תשאל אותי מה אני יודע, ואתן כמה רעיונות." if he else \
            f"How about learning something new about {site_name}? Ask me what I can do."
    if kind == "privacy":
        return ("השיחה נשמרת אצל צוות האתר, כדי לשפר את השירות ושנציג יוכל להמשיך מאיפה שהפסקנו. "
                "פרטים רגישים כמו מספר תעודת זהות או כרטיס אשראי מוסתרים אוטומטית, "
                "ופרטי קשר נשמרים רק אם בחרת להשאיר אותם לנציג. לכן עדיף לא לכתוב כאן מידע אישי שלא צריך.") if he else \
            ("The conversation is kept by the site's team to improve the service and so an agent can continue it. "
             "Sensitive numbers (ID, cards) are hidden automatically, and contact details are kept only if you leave them.")
    if kind == "you_knew":
        tail = " ואם תעדיף, נציג אנושי ישמח לעזור." if handoff else ""
        return (f"צודק{who}, ואני מצטער על הבלבול. כתוב לי שוב את השאלה המלאה ואחפש מחדש באתר.{tail}" if he else
                "You're right, sorry for the confusion. Write the full question again and I'll look again." +
                (" Or I can pass you to a person." if handoff else ""))
    if kind == "are_you_there":
        return pick([f"כאן{who}! {ask}", "כן, אני כאן ומקשיב. מה רצית לשאול?"]) if he else f"I'm here! {ask}"
    if kind == "wait":
        return pick(["בטח, קח את הזמן. אני כאן.", "אין בעיה, אני מחכה."]) if he else "Sure, take your time."
    if kind == "never_mind":
        return pick(["אין בעיה. אם תצטרך משהו, אני כאן.", "בסדר גמור. אני כאן אם תרצה לשאול משהו אחר."]) if he else \
            "No problem. I'm here if you need anything."
    if kind == "weather":
        return f"אין לי גישה לתחזית, אני יודע רק מה שכתוב באתר של {site_name}. אבל את השעה והתאריך אני כן יודע, אם זה עוזר 😊" if he else \
            f"I can't check the weather. I only know what's on the {site_name} website."
    if kind == "news":
        return f"אני לא עוקב אחרי חדשות, רק אחרי המידע באתר של {site_name}. {ask}" if he else \
            f"I don't follow the news, only the {site_name} website. {ask}"
    if kind == "my_name":
        if visitor:
            return f"קוראים לך {visitor} 😊" if he else f"Your name is {visitor} 😊"
        return "עוד לא אמרת לי איך קוראים לך. איך לפנות אליך?" if he else "You haven't told me your name yet. What should I call you?"
    if kind == "repeat":
        if last_answer:
            return ("בטח, הנה שוב:\n" if he else "Sure, here it is again:\n") + last_answer
        return "עוד לא אמרתי כלום חשוב 😊 " + ask if he else ask
    if kind == "interesting":  # normally answered from the site's pages; this is the fallback
        return f"בשמחה! תשאל אותי על {site_name}, ואם תרצה, תבקש \"מה אתה יודע לעשות\" ואתן כמה רעיונות." if he else \
            f"Gladly! Ask me about {site_name}, or ask what I can do for a few ideas."
    if kind == "meaning":
        return f"שאלה גדולה! אני רק בוט של {site_name}, אז אשאיר אותה לפילוסופים. בשאלות על האתר אני דווקא טוב 😊" if he else \
            "Big question! I'll leave it to the philosophers. Questions about the website, though, I'm good at."
    if kind == "feelings":
        return "אין לי רגשות אמיתיים, אני בוט. אבל אני כן נהנה (בערך) כשאני מצליח לעזור 😊" if he else \
            "I don't have real feelings, I'm a bot. But I like it (sort of) when I can help."
    return None
