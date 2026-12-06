# הפעלה בענן: שרת VPS עם 4GB

התיקייה הזו קיימת רק בענף `product`. הענף `main` (הגרסה האקדמית) לא כולל אותה, ולא צריך למחוק ממנו כלום לפני הגשה.

## מה יש כאן

| קובץ | תפקיד |
|---|---|
| `setup_vps.sh` | הקמה חד פעמית של שרת Ubuntu 24.04 חדש: חבילות, Swap, משתמש שירות, Python, Chromium, הגדרות, השירות, Caddy, חומת אש ו-SSH |
| `chatbot.service` | השרת כשירות systemd: תהליך אחד, מגבלות זיכרון, הקשחה |
| `Caddyfile` | HTTPS אוטומטי והעברה לשרת, שמאזין רק ל-127.0.0.1 |
| `env.production` | תבנית ה-`.env` של השרת: Gemini לתשובות ול-embeddings, בלי מודלים מקומיים |
| `backup.sh` | גיבוי חי של מסד הנתונים, של `data/` (כולל `access.key`) ושל `.env` |
| `chatbot-backup.service`, `chatbot-backup.timer` | גיבוי אוטומטי כל לילה ב-03:30 |
| `backup.conf` | כמה גיבויים לשמור, הצפנה, ועותק מחוץ לשרת |
| `restore.sh` | שחזור מגיבוי, אחרי שגיבה קודם את המצב הנוכחי |
| `update.sh` | עדכון לקוד החדש: גיבוי, `git pull`, הפעלה מחדש, בדיקת `/health`, וחזרה אוטומטית לגרסה הקודמת אם הבדיקה נכשלת |

## לפני שמתחילים

- **שרת VPS:** Ubuntu 24.04, 4GB RAM, 2 ליבות לפחות, 40GB דיסק.
- **מפתח SSH:** כבר מוגדר בשרת (`ssh-copy-id root@<השרת>`). ההתקנה מכבה כניסה עם סיסמה, ובלי מפתח היא מדלגת על השלב הזה כדי לא לנעול אתכם בחוץ.
- **דומיין:** רשומת A שמצביעה לכתובת של השרת, למשל `bot.example.com`. בלי זה Caddy לא יקבל תעודת HTTPS.
- **מפתח Gemini API:** מפרויקט Google Cloud **עם חיוב מופעל**. בשכבה החינמית Google רשאית להשתמש בשאלות ובתשובות לשיפור המוצרים שלה, וגם המגבלות נמוכות. לפני שמוכרים ללקוח, כדאי לקרוא את תנאי השימוש העדכניים של Gemini API, כולל הסעיף על שירותים שקטינים עשויים להשתמש בהם.

## התקנה

**1. נכנסים לשרת:**
```bash
ssh root@<כתובת השרת>
```

**2. מורידים את הקוד בעזרת מפתח פריסה לקריאה בלבד** (המאגר פרטי):
```bash
apt-get update && apt-get install -y git
ssh-keygen -t ed25519 -N "" -f /root/.ssh/chatty_deploy -C "chatbot server"
cat /root/.ssh/chatty_deploy.pub
```
מעתיקים את השורה שהודפסה ל-GitHub: המאגר `chatty-ai`, אחר כך Settings, Deploy keys, Add deploy key. **לא** מסמנים "Allow write access". ואז:
```bash
export GIT_SSH_COMMAND="ssh -i /root/.ssh/chatty_deploy -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
git clone -b product git@github.com:Maxonddd/chatty-ai.git /opt/chatbot
git -C /opt/chatbot config core.sshCommand "$GIT_SSH_COMMAND"
```

**3. מריצים את ההתקנה** (בערך 10 דקות; היא שואלת על מפתח Gemini ולא מציגה אותו):
```bash
sudo DOMAIN=bot.example.com EMAIL=you@example.com bash /opt/chatbot/deploy/setup_vps.sh
```
- אפשר להריץ אותה שוב בבטחה. `.env` קיים לא נדרס.
- **אפשרויות:**
  - `GEMINI_MODEL`: ברירת המחדל `gemini-3.5-flash-lite`, הזול והמהיר. אפשר `gemini-3.8-flash` לאיכות גבוהה יותר. שמות המודלים משתנים, אז כדאי לבדוק ב-https://ai.google.dev/gemini-api/docs/models.
  - `TZ_NAME`: ברירת המחדל `Asia/Jerusalem`.
  - `SWAP_GB`: ברירת המחדל 2.
  - `HARDEN_SSH=0`: לא לגעת בהגדרות SSH.

**4. בודקים SSH בחלון חדש** לפני שסוגרים את החיבור הקיים: `ssh root@<השרת>`. אם הכניסה עובדת, הכול בסדר.

**5. יוצרים את המנהל הראשון:**
```bash
cd /opt/chatbot && sudo -u chatbot .venv/bin/python -m app.cli create-user maxim --role admin --name "מקסים"
```
- נכנסים ל-`https://bot.example.com/admin/`.
- אימות דו-שלבי מוגדר בכניסה הראשונה, ושומרים את קודי השחזור.
- `ADMIN_TOKEN` לא עובד מבחוץ, והוא נשאר רק לשימוש מתוך השרת עצמו.

**6. מעבירים את הבוטים:**
- מעתיקים את קובצי הבוטים מהמחשב (`config\sites\*.yaml`) לשרת:
  ```bash
  scp config/sites/sce.yaml root@<השרת>:/opt/chatbot/data/sites/
  ssh root@<השרת> "chown chatbot:chatbot /opt/chatbot/data/sites/*.yaml && systemctl restart chatbot"
  ```
- אחר כך מריצים סריקה מלאה לכל בוט מלוח הבקרה. **חייבים לסרוק מחדש**, כי הווקטורים של bge-m3 מהמחשב המקומי לא מתאימים ל-Gemini, והם לא מתערבבים.
- מעדכנים באתרים של הלקוחות את קוד ההטמעה לכתובת החדשה.

## עבודה שוטפת

| מה | פקודה |
|---|---|
| עדכון לגרסה החדשה | `sudo /opt/chatbot/deploy/update.sh` |
| רק לבדוק אם יש משהו חדש | `sudo /opt/chatbot/deploy/update.sh --check` |
| מצב השירות וצריכת הזיכרון | `systemctl status chatbot` ו-`free -h` |
| יומן חי | `journalctl -u chatbot -f` |
| הפעלה מחדש | `sudo systemctl restart chatbot` (או "הפעלה מחדש עכשיו" בלוח הבקרה) |
| גיבוי עכשיו | `sudo /opt/chatbot/deploy/backup.sh` |
| הגיבוי הבא והקודם | `systemctl list-timers chatbot-backup.timer` |
| שחזור | `sudo /opt/chatbot/deploy/restore.sh /var/backups/chatbot/daily/<קובץ>` |
| שינוי הגדרות | `sudo nano /opt/chatbot/.env` ואחר כך `sudo systemctl restart chatbot` |

**כמה הערות על הפעלה מחדש ועדכון:**
- סריקות שרצו בזמן הפעלה מחדש ממשיכות לבד אחרי שהשרת עולה.
- `update.sh` מסרב לעבוד אם מישהו שינה קבצים של הקוד ישירות על השרת. שינויים נכנסים דרך git בלבד.

## גיבויים

- **מה נשמר:** מסד הנתונים (עותק חי של SQLite שנבדק עם `integrity_check`), כל `data/` ו-`.env`.
- **`access.key` הוא הקובץ הכי חשוב.** בלעדיו אי אפשר לקרוא את סודות האימות הדו-שלבי ואת רשימות תעודות הזהות, וכל המנהלים ננעלים בחוץ.
- **כמה נשמרים:** ב-`/var/backups/chatbot` נשמרים 7 גיבויים יומיים ו-4 שבועיים.
- **גיבוי שנמצא רק על השרת הוא לא גיבוי.** מגדירים עותק חיצוני ב-`/etc/chatbot/backup.conf`:
  1. **הצפנה:** במחשב שלכם (לא בשרת) מריצים `age-keygen -o chatbot-backup-key.txt`. את המפתח הציבורי (`age1...`) שמים ב-`AGE_RECIPIENT`, ואת הקובץ שומרים במקום בטוח.
  2. **עותק מחוץ לשרת:** בשרת מריצים `rclone config` (למשל Backblaze B2 או Google Drive), ואז ממלאים `RCLONE_REMOTE`.
- **שחזור של גיבוי מוצפן:** `restore.sh <file>.age --identity chatbot-backup-key.txt`. בשרת חדש מוסיפים `--with-env`.
- **כדאי לבדוק שחזור פעם אחת** על שרת ניסיון. אחרת אין דרך לדעת שהגיבויים באמת עובדים.

## מעקב והתראות

בלי התראות, אף אחד לא יודע שהשרת נפל או שהגיבוי נכשל. שני שירותים חינמיים סוגרים את זה:

**1. הגיבוי הלילי (healthchecks.io):**
1. נרשמים ב-https://healthchecks.io ויוצרים check חדש:
   - Period: 1 day.
   - Grace: 2 hours.
   - בהתראות מוסיפים מייל, ואם רוצים גם טלגרם או וואטסאפ.
2. מעתיקים את ה-Ping URL (`https://hc-ping.com/...`) לשורה הבאה ב-`/opt/chatbot/.env`:
   ```
   BACKUP_PING_URL=https://hc-ping.com/<המזהה שלכם>
   ```
3. בודקים: `sudo /opt/chatbot/deploy/backup.sh`. ב-healthchecks.io צריך להופיע ping ירוק.

מה תקבלו מעכשיו:
- **גיבוי שנכשל** שולח מייל מיד, יחד עם השורות האחרונות של היומן.
- **אם לא הגיע אף ping בזמן**, למשל כי השרת כבוי, ה-timer נעצר או הדיסק מלא, גם אז מגיע מייל.

**2. השרת עצמו (UptimeRobot או דומה):**
1. נרשמים ב-https://uptimerobot.com ויוצרים מוניטור:
   - Keyword monitor על `https://bot.example.com/health`.
   - המילה: `ok`.
   - בדיקה כל 5 דקות.
2. ההתראה מגיעה כשהשרת לא עונה, כשתעודת ה-HTTPS לא תקינה, או כשהשירות נפל ולא קם.

**3. עלויות Gemini:** ב-Google Cloud, תחת Billing ואז Budgets & alerts, מגדירים תקציב חודשי עם התראות ב-50%, 90% ו-100%. `DAILY_MESSAGES_PER_BOT` ב-`.env` מגביל את כמות ההודעות של כל בוט ביום.

## איכות החיפוש בלי reranker

בשרת אין bge-m3 ו-bge-reranker. החיפוש ההיברידי משתמש ב-BM25 וב-embeddings של Gemini, ונקודות החיתוך של "השאלה לא קשורה לאתר" כוילו במקור על ה-reranker. לכן כדאי למדוד לפני שמוכרים ללקוח:

1. **במחשב המקומי:** מעתיקים את הגדרות ה-Gemini מ-`env.production` ל-`.env`, סורקים את בוט הדוגמה ומריצים:
   ```bash
   python -m evaluation.run_eval demo-college evaluation/testset.demo.jsonl
   python -m evaluation.run_eval demo-college evaluation/testset.adversarial.demo.jsonl
   ```
2. **משווים** לתוצאות עם המודלים המקומיים.
3. **אם הבוט עונה על שאלות לא קשורות**, מעלים את `MIN_RELEVANCE_LOOSE` ו-`MIN_RELEVANCE_LLM`. **אם הוא מוותר על שאלות אמיתיות**, מורידים אותם.
4. **אם זה לא מספיק,** האפשרויות הבאות לפי הסדר:
   - דירוג מחדש עם Gemini על 12 המועמדים.
   - reranker מכווץ (ONNX int8, בערך 600MB) שנטען רק כשצריך.

## מה ההתקנה עושה לאבטחה

- **השירות:**
  - רץ כמשתמש `chatbot` בלי shell.
  - הקוד שייך ל-root וקריא בלבד בשביל השירות. השירות כותב רק ל-`data/`, ל-`logs/` ולתיקיית הבית שלו.
  - מאזין רק ל-`127.0.0.1:8080`, ורק Caddy פתוח החוצה.
  - `TRUSTED_PROXY=caddy`: הכתובת של המבקר נלקחת מהכתובת ש-Caddy הוסיף ב-`X-Forwarded-For`. את `CF-Connecting-IP` ואת `X-Real-IP` ש-Caddy מעביר הלאה השרת לא קורא, ו-Caddy גם מוחק אותם בדרך.
- **הקשחת systemd:** `ProtectSystem=strict`, `NoNewPrivileges` ו-`PrivateTmp`, עם מגבלת זיכרון `MemoryHigh=2600M` ו-`MemoryMax=3200M`. אם השירות חורג, רק הוא נעצר וקם מחדש, ו-SSH ממשיך לעבוד.
- **השרת:**
  - ufw פותח רק SSH, 80 ו-443.
  - SSH עם מפתח בלבד.
  - עדכוני אבטחה אוטומטיים.
  - שעון מסונכרן, כי קודי האימות הדו-שלבי תלויים בשעה נכונה.
  - יומן המערכת מוגבל ל-300MB.
- **הקובץ `.env`** בהרשאות 600 ושייך למשתמש השירות. הוא לא נכנס ל-git, והבדיקה שלפני push חוסמת אותו.

## תקלות נפוצות

- **אין HTTPS או Caddy נכשל:**
  - בודקים שרשומת ה-DNS כבר מצביעה לשרת (`dig +short bot.example.com`) ושפורטים 80 ו-443 פתוחים גם אצל ספק השרת.
  - היומן: `journalctl -u caddy -n 50`.
- **502 Bad Gateway:** השרת לא רץ. בודקים עם `journalctl -u chatbot -n 100`.
- **סריקות לא קוראות עמודים שדורשים דפדפן:**
  - ב-Ubuntu 24.04, AppArmor מגביל את ה-sandbox של Chromium.
  - בודקים ביומן אם יש שגיאות של `sandbox` או `namespace`.
  - הסריקה ממשיכה בהורדה רגילה גם בלי הדפדפן.
- **השירות נעצר בגלל זיכרון:** `journalctl -u chatbot | grep -i oom`. מורידים את `CRAWLER_MAX_PAGES` או מגדילים את השרת.
- **נעלתם את עצמכם בחוץ** (שכחתם סיסמה או איבדתם את הטלפון):
  ```bash
  cd /opt/chatbot && sudo -u chatbot .venv/bin/python -m app.cli create-user <name> --reset --reset-mfa
  ```
