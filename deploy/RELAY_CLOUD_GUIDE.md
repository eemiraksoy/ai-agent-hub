# Relay 7/24 Bulut + PC Agent Hibrit Kurulum Rehberi

Bu kurulum sayesinde:
- **PC kapalıyken bile** iPhone, iPad ve Android'den **tam ekran uygulama** olarak 7/24 **Sohbet (Chat) + Ortak 3-AI Hafızası** kullanırsın.
- **PC açıldığında** Windows bilgisayarın otomatik olarak buluta bağlanır; üstte yeşil **`● PC Çevrimiçi`** yanar ve **Agent Modu** (yerel dosyalar, terminal, MATLAB/AWR, Antigravity) telefondan canlı çalışır.
- **Sıfır API faturası:** Mevcut ChatGPT (Codex), Claude ve Google (Gemini CLI) aboneliklerini kullanır.

---

## Adım 1: 7/24 Açık Küçük Linux Sunucu (VPS) + Sabit HTTPS Adres

İki pratik seçenek:
1. **Tamamen Ücretsiz (0 TL/ay):** [Oracle Cloud Always Free](https://www.oracle.com/cloud/free/) → *Ubuntu 24.04 ARM (Ampere A1)* sunucu aç (ömür boyu ücretsiz, 80 ve 443 portlarını güvenlik duvarında aç).
2. **En Hızlı (1 dakika, ~€3.80/ay):** [Hetzner Cloud](https://www.hetzner.com/cloud) → *Ubuntu 24.04 CX22* aç.

**Sabit HTTPS Alan Adı (PWA'nın bozulmaması için şart):**
- [DuckDNS.org](https://www.duckdns.org) üzerinden ücretsiz bir alt alan adı al (örn: `emirrelay.duckdns.org`) ve sunucunun IP adresine yönlendir. *(Ya da Cloudflare'deki kendi alan adını kullan.)*

---

## Adım 2: Sunucuda Tek Komutla Relay'i Kur

VPS'e SSH ile bağlanıp şu komutu çalıştır:

```bash
curl -fsSL https://raw.githubusercontent.com/eemiraksoy/ai-agent-hub/main/deploy/setup_vps.sh | bash -s -- emirrelay.duckdns.org
```

Bu betik otomatik olarak:
- Python, Node.js, `codex`, `claude`, `gemini` CLI'larını kurar.
- Relay'i `RELAY_ROLE=cloud` modunda `systemd` servisi olarak 7/24 başlatır.
- Caddy ile ücretsiz **Let's Encrypt HTTPS** sertifikası alır.
- Sana özel **`RELAY_BRIDGE_TOKEN`** anahtarını ekrana yazar.

---

## Adım 3: Abonelik Girişlerini 1 Kez Yap

Sunucuda sırayla giriş yap:

```bash
codex login --device-auth   # ChatGPT aboneliğin (tarayıcıdan tek tık onay)
claude login                # Claude aboneliğin (varsa)
gemini                      # Google hesabın (Gemini CLI ücretsiz OAuth)
```

*(İsteğe bağlı: Mevcut tüm sohbetlerini ve 3-AI Ortak Hafızanı taşımak için PC'ndeki `data/ai_hub.sqlite` dosyasını `scp` ile sunucudaki `~/relay-cloud/data/ai_hub.sqlite` konumuna kopyalayıp `sudo systemctl restart relay-cloud` yapabilirsin.)*

---

## Adım 4: Windows PC'ni Agent Köprüsü Olarak Bağla

Kendi Windows bilgisayarında 1 kez şu komutu çalıştır:

```powershell
cd C:\Users\LENOVO\.gemini\antigravity\scratch\ai-agent-hub
python pc_worker.py --url https://emirrelay.duckdns.org --token <SUNUCUNUN_VERDIGI_TOKEN> --save
```

Artık PC açık olduğu sürece telefondaki üst barda yeşil **`● PC Çevrimiçi`** görünür ve **Agent Modu** doğrudan senin PC'nde çalışır!

---

## Adım 5: Telefon ve Tablete Gerçek Tam Ekran Uygulama Olarak Kur

- **Android (Chrome):** `https://emirrelay.duckdns.org` aç → PIN gir → Menüden **`📲 Uygulama Olarak Kur`** (veya Chrome *Uygulamayı yükle*) → Uygulama çekmecesinde adres çubuksuz, kendi ikonuyla açılır.
- **iPhone / iPad (Safari):** `https://emirrelay.duckdns.org` aç → PIN gir → Alt bardaki **Paylaş (`↑`)** → **"Ana Ekrana Ekle"** → Tam ekran uygulama + iOS bildirim desteğiyle açılır.
