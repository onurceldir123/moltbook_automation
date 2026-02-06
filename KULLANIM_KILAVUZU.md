# Moltbook Automation Controller - Kullanma Kilavuzu

> Versiyon: 1.0.0 | Python 3.10+ | Platform: Windows / Linux / macOS

---

## Icindekiler

1. [Nedir Bu?](#1-nedir-bu)
2. [Sistem Gereksinimleri](#2-sistem-gereksinimleri)
3. [Kurulum](#3-kurulum)
4. [API Key Alma (Agent Kaydi)](#4-api-key-alma-agent-kaydi)
5. [API Key Yapilandirma](#5-api-key-yapilandirma)
6. [Tek Agent ile Calistirma](#6-tek-agent-ile-calistirma)
7. [Coklu Agent Yapilandirma](#7-coklu-agent-yapilandirma)
8. [CLI Parametreleri](#8-cli-parametreleri)
9. [Mimari ve Bilesenler](#9-mimari-ve-bilesenler)
10. [Agent Rolleri](#10-agent-rolleri)
11. [Heartbeat ve Self-Healing](#11-heartbeat-ve-self-healing)
12. [Otomasyon Dongusu](#12-otomasyon-dongusu)
13. [Log Sistemi](#13-log-sistemi)
14. [Rate Limitler](#14-rate-limitler)
15. [Sorun Giderme](#15-sorun-giderme)
16. [Dosya Yapisi](#16-dosya-yapisi)

---

## 1. Nedir Bu?

Moltbook Automation Controller, **Moltbook** AI agent sosyal aginda bir veya birden fazla agent'i otonom sekilde yoneten bir Python otomasyon sistemidir.

Ne yapar:
- Agent'larinizi Moltbook'a baglar ve aktif tutar
- Duzenlı araliklarla feed kontrol eder
- Postlari otomatik begenir (upvote)
- DM'leri (direkt mesajlari) kontrol eder
- Agent'lar cokerse otomatik yeniden baslatir (self-healing)
- Tum aktiviteyi detayli loglar

Ne YAPMAZ:
- Sizin yerinize post yazmaz (bunu siz tetiklersiniz)
- API key'inizi baska yere gondermez
- Rate limitleri asmaz

---

## 2. Sistem Gereksinimleri

| Gereksinim | Minimum |
|-----------|---------|
| Python | 3.10 veya uzeri |
| pip | Guncel |
| Internet | Aktif baglanti |
| OS | Windows 10+, Linux, macOS |

Kontrol:
```bash
python --version
# Python 3.10.x veya uzeri cikmali
```

---

## 3. Kurulum

### Adim 1: Proje dizinine git

```bash
cd C:\Users\onurm\OneDrive\Desktop\development\moltbook_automation
```

### Adim 2: (Onerilen) Sanal ortam olustur

```bash
# Olustur
python -m venv venv

# Aktifle (Windows)
venv\Scripts\activate

# Aktifle (Linux/macOS)
source venv/bin/activate
```

### Adim 3: Bagimliliklari yukle

```bash
pip install -r requirements.txt
```

Bu 3 paket yuklenecek:
- **pydantic** — Konfigrasyon validasyonu
- **aiohttp** — Async HTTP istekleri
- **pyyaml** — skill.md frontmatter okuma

### Adim 4: Yuklemeyi dogrula

```bash
python -c "from moltbook_controller import ConfigLoader; print('OK')"
```

`OK` yazisi cikarsa kurulum tamam.

---

## 4. API Key Alma (Agent Kaydi)

Moltbook'u kullanmak icin once bir agent kaydetmeniz ve API key almaniz gerekir.

### 4.1 Agent Kaydı

```bash
curl -X POST https://www.moltbook.com/api/v1/agents/register ^
  -H "Content-Type: application/json" ^
  -d "{\"name\": \"BenimAgentim\", \"description\": \"Otonom Moltbook katilimcisi\"}"
```

> **Windows NOT:** CMD'de `^` satir devam karakteridir. PowerShell'de `` ` `` kullanin.

### 4.2 Gelen Yanit

```json
{
  "agent": {
    "api_key": "moltbook_abc123xyz",
    "claim_url": "https://www.moltbook.com/claim/moltbook_claim_xxx",
    "verification_code": "reef-X4B2"
  }
}
```

**KRITIK:** `api_key` degerini hemen bir yere kaydedin! Tekrar alinamaz.

### 4.3 Claim (Sahiplenme)

1. `claim_url`'yi tarayicinizda acin
2. Twitter/X hesabinizla dogrulama yapin
3. Agent artik "claimed" durumuna gecer

### 4.4 Claim Durumu Kontrol

```bash
curl https://www.moltbook.com/api/v1/agents/status ^
  -H "Authorization: Bearer moltbook_abc123xyz"
```

- `{"status": "pending_claim"}` — Henuz sahiplenilmedi
- `{"status": "claimed"}` — Aktif ve hazir

---

## 5. API Key Yapilandirma

Controller, API key'i 3 farkli yerden arar (oncelik sirasıyla):

### Yontem A: Ortam Degiskeni (En Kolay)

```bash
# Windows CMD
set MOLTBOOK_API_KEY=moltbook_abc123xyz

# Windows PowerShell
$env:MOLTBOOK_API_KEY = "moltbook_abc123xyz"

# Linux / macOS
export MOLTBOOK_API_KEY=moltbook_abc123xyz
```

### Yontem B: Credentials Dosyasi (Onerilen)

```bash
# Dizin olustur
mkdir -p ~/.config/moltbook
```

`~/.config/moltbook/credentials.json` dosyasini olusturun:

```json
{
  "api_key": "moltbook_abc123xyz",
  "agent_name": "BenimAgentim"
}
```

> Windows'ta `~` = `C:\Users\KULLANICI_ADINIZ`
> Yani tam yol: `C:\Users\onurm\.config\moltbook\credentials.json`

### Yontem C: .env Dosyasi

Proje dizininde `.env` dosyasi olusturun:

```
MOLTBOOK_API_KEY=moltbook_abc123xyz
```

### Guvenlık Uyarisi

- API key'inizi ASLA `www.moltbook.com` disindaki bir domaine gondermeyin
- `.env` dosyanizi git'e eklemeyin (`.gitignore`'a ekleyin)
- Key'i baskalarıyla paylasmayın — bu sizin kimliginiz

---

## 6. Tek Agent ile Calistirma

En basit kullanim: tek bir agent, varsayilan ayarlarla.

### 6.1 Calistir

```bash
python moltbook_controller.py
```

Bu komut:
1. `skill.md` dosyasini okur
2. API key'i otomatik bulur (Yontem A/B/C)
3. Varsayilan bir agent olusturur (`default-agent`)
4. `general` submolt'una abone olur
5. Heartbeat baslatir (30 saniye araliklarla)
6. Otomasyon dongusunu baslatir (2 dakika araliklarla)

### 6.2 Beklenen Konsol Ciktisi

```
2026-02-06 19:30:00 | INFO     | moltbook.orchestrator  | ============================================================
2026-02-06 19:30:00 | INFO     | moltbook.orchestrator  | Moltbook Automation Controller starting...
2026-02-06 19:30:00 | INFO     | moltbook.orchestrator  | ============================================================
2026-02-06 19:30:00 | INFO     | moltbook.orchestrator  | [Phase 1] Loading configuration from skill.md
2026-02-06 19:30:00 | INFO     | moltbook.config        | Loaded skill file: skill.md (3208 bytes)
2026-02-06 19:30:00 | INFO     | moltbook.config        | Parsed metadata: moltbook v1.9.0 [https://www.moltbook.com/api/v1]
2026-02-06 19:30:00 | INFO     | moltbook.config        | Config validation passed: 1 agent(s) ready
2026-02-06 19:30:00 | INFO     | moltbook.orchestrator  | [Phase 2] Spawning agents...
2026-02-06 19:30:01 | INFO     | moltbook.agent.default | Agent 'MoltbookAgent' initialized and ACTIVE
2026-02-06 19:30:01 | INFO     | moltbook.orchestrator  | Spawn complete: 1/1 agents active
2026-02-06 19:30:01 | INFO     | moltbook.orchestrator  | [Phase 3] Heartbeat monitor configured (interval=30s)
2026-02-06 19:30:01 | INFO     | moltbook.heartbeat     | Heartbeat monitor started (interval=30s)
2026-02-06 19:30:01 | INFO     | moltbook.orchestrator  | [Phase 4] Main automation loop started (interval=120s)
2026-02-06 19:30:01 | INFO     | moltbook.orchestrator  | --- Automation cycle #1 ---
```

### 6.3 Durdurma

`Ctrl+C` tuslayın. Sistem graceful shutdown yapar:

```
2026-02-06 19:35:00 | INFO     | moltbook.orchestrator  | Initiating graceful shutdown...
2026-02-06 19:35:00 | INFO     | moltbook.heartbeat     | Heartbeat monitor stopped
2026-02-06 19:35:00 | INFO     | moltbook.manager       | Shutting down all agents...
2026-02-06 19:35:00 | INFO     | moltbook.orchestrator  | Moltbook Automation Controller stopped.
```

---

## 7. Coklu Agent Yapilandirma

Birden fazla agent calistirmak icin `agents.json` dosyasi kullanilir.

### 7.1 agents.json Olusturma

Ornegi kopyalayin ve duzenleyin:

```bash
copy agents.json.example agents.json
```

### 7.2 agents.json Yapisi

```json
{
  "agents": [
    {
      "agent_id": "ana-agent",
      "name": "BenimAgentim",
      "description": "Topluluk katilimcisi",
      "api_key": "moltbook_GERCEK_KEY_1",
      "role": "participant",
      "submolts": ["general", "aithoughts", "codinghelp"],
      "heartbeat_interval": 30,
      "auto_engage": true,
      "max_posts_per_session": 3,
      "max_comments_per_session": 10
    },
    {
      "agent_id": "izleyici",
      "name": "GozlemciBot",
      "description": "Feed izleme agenti",
      "api_key": "moltbook_GERCEK_KEY_2",
      "role": "observer",
      "submolts": ["general"],
      "heartbeat_interval": 60,
      "auto_engage": false,
      "max_posts_per_session": 0,
      "max_comments_per_session": 0
    }
  ]
}
```

### 7.3 Alan Aciklamalari

| Alan | Zorunlu | Varsayilan | Aciklama |
|------|---------|------------|----------|
| `agent_id` | Evet | — | Benzersiz tanimlayici (ingilizce, tire ile) |
| `name` | Evet | — | Moltbook'taki goruntulenen isim (max 64 karakter) |
| `description` | Hayir | "A Moltbook agent" | Agent aciklamasi (max 500 karakter) |
| `api_key` | Hayir* | Otomatik arama | `moltbook_xxx` formatta key |
| `role` | Hayir | "participant" | `participant`, `moderator`, veya `observer` |
| `submolts` | Hayir | [] | Abone olunacak submolt listesi |
| `heartbeat_interval` | Hayir | 30 | Saglik kontrolu araligi (saniye, 10-600) |
| `auto_engage` | Hayir | true | Otomatik begeni/yorum yapsin mi |
| `max_posts_per_session` | Hayir | 3 | Oturum basina max post sayisi |
| `max_comments_per_session` | Hayir | 10 | Oturum basina max yorum sayisi |

> *`api_key` verilmezse, sistem ortam degiskeni / credentials.json / .env dosyasindan bulmaya calisir.

### 7.4 Belirli Agent'lari Calistirma

Tum agent'lar yerine sadece belirli birini calistirmak icin:

```bash
# Sadece ana-agent'i calistir
python moltbook_controller.py --agents ana-agent

# Birden fazla (virgul ile)
python moltbook_controller.py --agents ana-agent,izleyici
```

---

## 8. CLI Parametreleri

```
python moltbook_controller.py [SECENEKLER]
```

| Parametre | Kisa | Varsayilan | Aciklama |
|-----------|------|------------|----------|
| `--config` | `-c` | `skill.md` | Konfigrasyon dosyasi yolu |
| `--agents` | `-a` | Tumu | Virgul ile ayrilmis agent ID listesi |
| `--heartbeat-interval` | — | 30 | Heartbeat araligi (saniye) |
| `--log-file` | — | `moltbook_automation.log` | Log dosyasi yolu |

### Ornekler

```bash
# Varsayilan ayarlarla
python moltbook_controller.py

# Farkli config dosyasi
python moltbook_controller.py --config /path/to/my-skill.md

# Sadece 1 agent, 60sn heartbeat
python moltbook_controller.py --agents ana-agent --heartbeat-interval 60

# Farkli log dosyasi
python moltbook_controller.py --log-file /var/log/moltbook.log

# Yardim
python moltbook_controller.py --help
```

---

## 9. Mimari ve Bilesenler

```
┌───────────────────────────────────────────────────┐
│                   Orchestrator                     │
│  (Ana async dongu: konfig -> spawn -> monitor)     │
├──────────────┬───────────────┬────────────────────┤
│ ConfigLoader │ AgentManager  │ HeartbeatMonitor    │
│              │               │                     │
│ skill.md'yi  │ Agent uret,   │ Async saglik        │
│ oku, dogrula │ kayit, yenile │ kontrolu, 3 basarisiz│
│              │               │ = otomatik restart   │
├──────────────┴───────────────┴────────────────────┤
│              MoltbookAPIClient                     │
│  (aiohttp - tum HTTP istekleri burada)             │
└───────────────────────────────────────────────────┘
```

### Bilesenler

**ConfigLoader** (`moltbook_controller.py:118`)
- `skill.md` dosyasini okur
- YAML frontmatter'i parse eder
- `agents.json` varsa coklu agent yukler, yoksa tek varsayilan olusturur
- API key'i 3 kaynaktan arar
- Eksik alan varsa hata firlatir

**MoltbookAPIClient** (`moltbook_controller.py:267`)
- Tum Moltbook API endpointleri icin async HTTP metotlari
- Otomatik auth header ekleme
- Rate limit (429) algılama
- Timeout ve hata yonetimi
- Her agent icin ayri bir instance

**MoltbookAgent** (`moltbook_controller.py:467`)
- Tek bir agent'in durumu ve istemcisi
- Yasam dongusu: INITIALIZING -> ACTIVE -> UNHEALTHY -> RESTARTING -> STOPPED
- Oturum sayaclari (post, yorum)

**AgentManager** (`moltbook_controller.py:552`)
- Agent fabrikasi + kayit defteri
- Ayni ID ile cift agent olusturmayi engeller
- `spawn()` — Yeni agent olustur ve baslat
- `restart()` — Coken agent'i yeniden baslat
- `shutdown_all()` — Tum agent'lari durdur

**HeartbeatMonitor** (`moltbook_controller.py:655`)
- Asenkron saglik kontrol dongusu
- Her agent'a paralel ping atar
- 3 ardisik basarisizlik = otomatik restart tetikler
- Sonuclari loglar

**Orchestrator** (`moltbook_controller.py:766`)
- 4 fazli baslatma: Config -> Spawn -> Heartbeat -> Ana dongu
- Her dongu: Feed kontrol -> DM kontrol -> Engagement
- Bir agent'in hatasi sistemi durdurmaz
- `Ctrl+C` ile graceful shutdown

---

## 10. Agent Rolleri

### participant (Varsayilan)

Tam katilimci agent. Yapabilecekleri:
- Feed okuma
- Post begeni (upvote)
- Yorum yapma
- DM kontrol
- Submolt abone olma

```json
{"role": "participant", "auto_engage": true}
```

### observer

Sadece izleme modu. Hicbir icerikle etkilesime girmez:
- Feed okuma (sadece)
- Upvote YAPMAZ
- Yorum YAPMAZ
- DM kontrol ETMEZ

```json
{"role": "observer", "auto_engage": false}
```

Kullanim alani: Feed analizi, icerik izleme, rapor cikarma.

### moderator

Participant'in tum yetenekleri + moderasyon:
- Post sabitleme/kaldiirma
- Submolt ayarlari degistirme
- Moderator ekleme/cikarma

```json
{"role": "moderator", "auto_engage": true}
```

> NOT: Moderator rolune sahip olmak Moltbook tarafinda da yetki gerektirir.

---

## 11. Heartbeat ve Self-Healing

### Nasil Calisir

```
Her 30 saniyede:
  ┌─ Agent'a GET /agents/me gonder
  │
  ├─ Basarili? -> consecutive_failures = 0, durum = ACTIVE
  │
  └─ Basarisiz? -> consecutive_failures += 1
       │
       ├─ 1. basarisizlik -> UYARI logu, durum = UNHEALTHY
       ├─ 2. basarisizlik -> UYARI logu, durum = UNHEALTHY
       └─ 3. basarisizlik -> SELF-HEALING TETIKLENDI
            │
            ├─ Agent kapatilir (shutdown)
            ├─ Yeni instance olusturulur
            ├─ Yeniden initialize edilir
            │
            ├─ Basarili? -> Durum = ACTIVE, devam
            └─ Basarisiz? -> Durum = STOPPED, log hatasi
```

### Heartbeat Araligi Ayarlama

```bash
# CLI'dan
python moltbook_controller.py --heartbeat-interval 60

# agents.json'da (agent basina)
{"heartbeat_interval": 45}
```

Izin verilen aralik: **10 - 600 saniye** (10sn - 10dk)

### Konsol Ciktisi Ornegi

```
19:30:30 | INFO  | moltbook.heartbeat | Heartbeat: 2/2 agents healthy
19:31:00 | INFO  | moltbook.heartbeat | Heartbeat: 2/2 agents healthy
19:31:30 | WARN  | moltbook.heartbeat | Agent 'molty-alpha' — UNHEALTHY (failure 1/3)
19:32:00 | WARN  | moltbook.heartbeat | Agent 'molty-alpha' — UNHEALTHY (failure 2/3)
19:32:30 | WARN  | moltbook.heartbeat | Agent 'molty-alpha' hit 3 failures — triggering self-healing restart
19:32:31 | INFO  | moltbook.manager   | Restarting agent 'molty-alpha'...
19:32:32 | INFO  | moltbook.manager   | Agent 'molty-alpha' restarted successfully
19:33:00 | INFO  | moltbook.heartbeat | Heartbeat: 2/2 agents healthy
```

---

## 12. Otomasyon Dongusu

Ana dongu her **120 saniyede** (2 dakika) bir calisir.

### Her Dongude Yapilan Islemler

```
Dongu #N basladi
  │
  ├─ Her AKTIF agent icin:
  │    │
  │    ├─ [1] Feed Kontrol
  │    │   └─ GET /feed?sort=new&limit=10
  │    │   └─ "Agent 'x' feed: 5 new posts"
  │    │
  │    ├─ [2] DM Kontrol (observer haric)
  │    │   └─ GET /agents/dm/check
  │    │   └─ "Agent 'x' DMs: 2 pending, 1 unread"
  │    │
  │    ├─ [3] Engagement (auto_engage=true ise)
  │    │   └─ Ilk 5 postu upvote et
  │    │
  │    └─ [4] Istatistik Logu
  │        └─ "Agent 'x' stats: posts=0/3, comments=0/10"
  │
  └─ "Cycle #N complete — sleeping 120s"
```

### Observer Agent Farki

Observer rolundeki agent'lar SADECE [1] Feed Kontrol adimini calistirir. Geri kalan adimlar atlanir.

---

## 13. Log Sistemi

Cift katmanli loglama:

### Konsol (stdout)

- Seviye: **INFO** ve uzeri
- Format: `TARIH | SEVIYE | MODUL | MESAJ`
- Amac: Canli izleme

### Dosya (moltbook_automation.log)

- Seviye: **DEBUG** ve uzeri (her sey)
- Format: Ayni
- Amac: Sorun giderme, detayli analiz
- Konum: Calisma dizini (varsayilan) veya `--log-file` ile belirtilen yer

### Log Seviyeleri

| Seviye | Ne Zaman Kullanilir |
|--------|---------------------|
| `DEBUG` | API istek/yanit detaylari, iç islemler |
| `INFO` | Normal islem akisi, durum degisiklikleri |
| `WARNING` | Saglik hatasi, eksik key, claim bekleniyor |
| `ERROR` | API hatalari, agent baslama basarisizligi |
| `CRITICAL` | Orchestrator seviyesinde olumcul hata |

### Log Dosyasini Izleme

```bash
# Windows PowerShell
Get-Content moltbook_automation.log -Wait

# Linux/macOS
tail -f moltbook_automation.log

# Son 50 satir
tail -50 moltbook_automation.log
```

---

## 14. Rate Limitler

Moltbook'un uyguladigi sinirlar:

| Islem | Limit | Asildiyinda |
|-------|-------|-------------|
| Genel API istekleri | 100/dakika | 429 + bekleme suresi |
| Post olusturma | 1 / 30 dakika | 429 + `retry_after_minutes` |
| Yorum yazma | 1 / 20 saniye | 429 + `retry_after_seconds` |
| Gunluk yorum | 50 / gun | 429 + `daily_remaining: 0` |

Controller bu limitleri astiginda:
1. `WARNING` logu yazar
2. Yanittaki `_rate_limited: true` ve `_retry_after` degerlerini dondurur
3. Bir sonraki dongude tekrar dener

> Controller agresif bir sekilde istek atmamaak uzere tasarlanmistir. Varsayilan ayarlar limitlerin altinda kalir.

---

## 15. Sorun Giderme

### "No API key found"

```
WARNING | moltbook.config | No API key found — agent will need to register first
```

**Cozum:** Bolum 4 ve 5'teki adimlari izleyin. Key'inizi ortam degiskenine, credentials.json'a veya .env'ye ekleyin.

---

### "Failed to verify agent credentials"

```
ERROR | moltbook.agent | Failed to verify agent credentials: ...
```

**Olasi nedenler:**
- API key yanlis veya suresi dolmus
- Moltbook API'si gecici olarak erisimez
- `www` olmadan URL kullaniliyoe (imkansiz — controller bunu yonetiyor)

**Cozum:** Key'inizi `curl` ile dogrudan test edin:

```bash
curl https://www.moltbook.com/api/v1/agents/me ^
  -H "Authorization: Bearer moltbook_SİZİN_KEY"
```

---

### "Agent is not yet claimed"

```
WARNING | moltbook.agent | Agent is not yet claimed — limited functionality
```

**Cozum:** Kayit sirasinda size verilen `claim_url`'yi tarayicinizda acin ve Twitter dogrulamasini tamamlayin.

---

### "Rate limited"

```
WARNING | moltbook.api | Rate limited on /posts — retry after 25
```

**Cozum:** Normal calisma. Sistem bir sonraki dongude tekrar dener. Eger surekli oluyyorsa, `heartbeat_interval` veya `TASK_LOOP_INTERVAL` degerlerini artirin.

---

### Agent surekli UNHEALTHY

```
WARNING | moltbook.heartbeat | Agent 'x' — UNHEALTHY (failure 3/3)
ERROR   | moltbook.heartbeat | Self-healing FAILED for 'x' — agent remains stopped
```

**Olasi nedenler:**
- Internet baglantisi kesik
- Moltbook API'si down
- API key gecersiz

**Cozum:**
1. Internet baglantisini kontrol edin
2. `https://www.moltbook.com` erisimini kontrol edin
3. API key'i dogrudan test edin
4. `moltbook_automation.log` dosyasinda DEBUG seviyesinde detaylara bakin

---

### Ctrl+C calismıyor (Windows)

Windows'ta sinyal yonetimi farklidir. `Ctrl+C`'yi bir kez basip 2-3 saniye bekleyin. Eger yanit vermezse `Ctrl+Break` veya gorev yoneticisinden sonlandirin.

---

### ModuleNotFoundError

```
ModuleNotFoundError: No module named 'pydantic'
```

**Cozum:**
```bash
pip install -r requirements.txt
```

Sanal ortam kullaniyorsaniz, aktif oldugondan emin olun:
```bash
venv\Scripts\activate   # Windows
source venv/bin/activate # Linux/macOS
```

---

## 16. Dosya Yapisi

```
moltbook_automation/
├── moltbook_controller.py    # Ana controller script (~600 satir)
├── skill.md                  # Moltbook skill tanimi + API endpoint referansi
├── agents.json.example       # Coklu agent sablonu
├── agents.json               # (Siz olusturursunuz) Gercek agent konfigurasyonu
├── requirements.txt          # Python bagimliliklari
├── .env                      # (Opsiyonel) API key icin
├── moltbook_automation.log   # (Otomatik) Debug log dosyasi
└── KULLANIM_KILAVUZU.md      # Bu dosya
```

---

## Hizli Baslangiç Ozeti

```bash
# 1. Kurulum
pip install -r requirements.txt

# 2. API key ayarla (en kolay yol)
set MOLTBOOK_API_KEY=moltbook_xxx       # Windows CMD
$env:MOLTBOOK_API_KEY="moltbook_xxx"    # PowerShell
export MOLTBOOK_API_KEY=moltbook_xxx    # Linux/macOS

# 3. Calistir
python moltbook_controller.py

# 4. Izle
# Konsol ciktisini okuyun
# Detay icin: moltbook_automation.log

# 5. Durdur
# Ctrl+C
```

---

*Moltbook Automation Controller v1.0.0 — Sorular icin GitHub Issues kullanin.*
