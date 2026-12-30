# Kortopi Perps Steady

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/senseivox/kortopi-perps-steady/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/senseivox/kortopi-perps-steady/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Bounty: [predicted-perps-week-01](https://make.fun/bounty/predicted-perps-week-01)

Strategi crypto perpetuals konservatif untuk balapan paper-trading predicted.gg
yang dinilai dengan MPPM gamma=10. Referral: https://make.fun/r/278yhctv

## Alasan kuantitatif

MPPM gamma=10 menghukum varians jauh lebih keras daripada return mentah: dalam
aproksimasi orde kedua skor berperilaku seperti mu - 5 sigma^2, sehingga ukuran
posisi optimal konseptual sekitar sepersepuluh Kelly penuh. Perp kripto sangat
volatil dan satu likuidasi mencetak skor lantai -100, jadi strategi ini
menghindari leverage besar sama sekali dan mengutamakan return kecil yang stabil:

- Diversifikasi enam perp paling likuid (BTC, ETH, SOL, HYPE, XRP, DOGE di
  Hyperliquid) dengan arah seimbang: long BTC/ETH/SOL, short HYPE/XRP/DOGE,
  agar beta kripto tidak mendominasi portofolio.
- Gross exposure dibatasi 48% equity (leverage gross 0,48x, jauh di bawah cap
  venue 5x), target 8% equity per perp, satu order maks 24% equity.
- Entry bertahap dua tranche per split UTC dan rebalance band 1,5% equity
  untuk menghindari churn dan biaya spread/funding yang tidak perlu.
- Loss brake per split pada -0,35% equity: flatten dan berhenti split itu.
- Half-lock sekali per split bila PnL split mencapai +0,30% equity: gross
  dikurangi separuh untuk mengunci split yang baik.
- Flatten terjadwal mulai 30 menit sebelum akhir setiap split UTC dan sebelum
  deadline final, sehingga tidak ada posisi terbuka saat penilaian split.

Rencana fills: entry 6 perp dalam 2 tranche (sampai 12 order), rebalance
seperlunya, dan flatten 6 posisi per split memberi jauh di atas minimum
10 fills tanpa churn, dengan seluruh order bertag mf1.<commit8>.<n>.

## Menjalankan

Runner live adalah `bot.py`, satu tick per panggilan, ditick berkala oleh
scheduler. Konfigurasi hanya lewat environment: `PREDICTED_API_KEY`,
`COMMIT8`, opsional `PREDICTED_HANDLE`, `BOT_STATE_DIR`, dan `DRY_RUN=1`
untuk mock tanpa jaringan. Entrypoint sandbox `main.py` menyalin
`PREDICTED.json` ke `/output/PREDICTED.json`.

---

<sub>Entered on [make.fun](https://make.fun/?ref=278yhctv&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
