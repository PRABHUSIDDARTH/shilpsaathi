# ShilpSaathi

**One voice note. Two taps. From workshop to buyer.**

A prototype AI agent meant to help artisans and weavers sell directly to buyers who value their craft. Built for the Tech4Bharat GAVS Hackathon, **Problem 7.1** (Agentic AI). Prototype round.

**Team:** glyphic | Prabhu Siddarth, Rachna, Sujitha Chandrasekhar
**Status:** Prototype. See "What is real vs. simulated" below.

---

## The problem

Artisans sell mostly through traders and local fairs. Listing online needs photography and digital skills, the craft's story and the maker's name get lost, and bulk negotiation happens without market-rate information. Margins stay thin and middlemen keep the larger share.

## What ShilpSaathi does

1. **Send** product photos and a Tamil or English voice note on Telegram.
2. **Review** the maker's story, claim evidence and price. Reply if the bot asks for missing details.
3. **Approve**, **Edit** or **Reject** the listing. Approval gives you a public page with a QR code and a link to the approval audit.

Not built: buyer feed, matching, negotiation, voice read-back (TTS), Hindi and a voice clip on the page. The live model calls (Gemini, with Groq as backup) have been tried on one test item only, and no comparables are verified yet, so prices are the cost floor only.

## Design principles

- **Agents propose, humans commit.** No price, quantity or deadline is committed without the maker's explicit approval.
- **Faithfulness Guard.** Every claim in a listing must trace to something the artisan said or a photo observation they confirmed. Unsupported claims (heritage, "organic", certifications) are blocked.
- **Approval Gate.** A state machine in code, not a prompt. Expired requests never auto-approve, and any later change to terms needs fresh approval.
- **Grounded pricing.** Code computes the price from cost and cited comparables, with a confidence level. The model only explains it. When data is thin, the system says so. Today no comparables are verified, so the price is the cost floor only.
- **Maker's name stays attached** to the product everywhere it appears.

## How it works

```
Artisan (voice + photos)
   -> Telegram
   -> Transcription, photo observations and story draft: Gemini, with Groq as backup
   -> Cost floor and comparables check (no verified comparables yet: data/comps.csv has only its header)
   -> Faithfulness Guard
   -> Approval Gate -> Artisan taps Approve / Edit / Reject
   -> Published listing page (QR and approval audit)
```

Full design, data model, flows and evaluation plan: [ARCHITECTURE.md](./Architecture.md)

## What is real vs. simulated

| Area | Prototype status |
|---|---|
| Voice and photo intake (Tamil or English) | Tested offline with fake models. Run live on one Tamil voice note with photos of a test item. |
| Gemini integration | Run live on one test item. Calls often returned "high demand" errors. |
| Groq backup | Run live on the same item. Its Tamil transcript was much worse than Gemini's. |
| Speech-to-text comparison (Gemini vs Whisper) | Not measured. One clip was tried with each. Tamil accuracy is unknown. |
| Faithfulness Guard with claim trace | Real. Checked on synthetic, self-written cases only. |
| Pricing logic with cited comparables | Code complete. With the shipped CSV, listings show the cost floor with low confidence. |
| Market comparables | **None verified yet.** `data/comps.csv` contains only its header. |
| Approval Gate and audit log | Real |
| Story page with QR | Real. Photos are resized and re-encoded as JPEGs without metadata. |
| Text read-back with a Tamil summary | Real as code. The summary comes from the model. |
| Voice read-back (TTS) | Not built |
| Hindi | Not built |
| Voice clip on the public page | Not built |
| Buyer feed and requirement form | Not built |
| Matching and proposals | Not built |
| Negotiation | Not built |
| Artisans | Test personas only |
| `/demo` listing and prices | Simulated |
| Offline browser demo | Synthetic audio, prepared transcript and generated image. Runs the real evidence check, cost floor, approval gate, buyer page and audit. |
| Open-network listing, UPI payments, logistics | Not built (roadmap) |

## Tech stack

Python 3.12, python-telegram-bot, Gemini with Groq (Whisper, Qwen, GPT-OSS) as backup, FastAPI with Jinja2, SQLite with SQLAlchemy, local media storage, Pillow with pillow-heif, and qrcode. No TTS is used. Speech-to-text goes to Gemini, or to Whisper on Groq as backup.

## Run locally

Use Python 3.12 and [uv](https://docs.astral.sh/uv/). The live intake flow needs Telegram and a Gemini or Groq key.

1. Run `uv sync`. Create a local `.env` using the variable names in [.env.example](./.env.example). Set `TELEGRAM_BOT_TOKEN` from @BotFather and `GEMINI_API_KEY` and/or `GROQ_API_KEY` for AI intake. With both, each step that Gemini cannot answer (within 15 seconds) goes to Groq, so your photos, voice note and transcript may be sent to both companies. Set `LABOUR_RATE_INR` and `OVERHEAD_INR` to the amounts agreed with the artisan. The supplied defaults are assumptions.
2. Start the bot.
   ```
   uv run python -m shilpsaathi.channel.telegram_bot
   ```
3. Message the bot while the allowlist is empty. It replies privately with your Telegram user ID. Add it to `ARTISAN_TELEGRAM_IDS` in `.env` and restart the bot.
4. In a second terminal, start the web server. Both processes use the same `DB_PATH` and `MEDIA_DIR`.
   ```
   uv run python -m shilpsaathi.web.app
   ```
5. Send photos of an item you own or have permission to photograph. Telegram compresses ordinary photos. Send JPEG, PNG, WebP or HEIC as a file (up to 20 MB) to retain the original. Then send a Tamil or English voice note with the craft, material, size in centimetres, hours worked, material cost in rupees and the details you want buyers to know. Speak the measurements and costs clearly. If the bot asks for details, reply once with the missing information, using digits for numbers in a text reply.
6. Check the bot's read-back. Tap **Edit** and send a correction to get a new draft, **Reject** to decline, or **Approve** to publish the version you reviewed.
7. Open the link from the bot. Check the maker name, story, price, claim trace, photos and QR code. Open **View approval audit** to see the versions, events, approval times and hashes.

The default link works on the computer running the web server. To scan the QR from another device through a tunnel, point the tunnel at `http://127.0.0.1:8000`, set `PUBLIC_BASE_URL` to its public HTTPS address and restart both processes. Use test personas and remember that a published listing and its audit are public.

For a gate demo without Gemini, leave `GEMINI_API_KEY` and `GROQ_API_KEY` empty, send `/demo` and tap **Approve**. To check expiry, set `APPROVAL_TTL_MINUTES=1`, restart the bot, send `/demo` and wait over a minute before tapping.

By default, originals are saved to `var/media/` and the gate database to `var/shilpsaathi.db`. Both paths are git-ignored. Run the offline tests with `.venv/bin/python -m pytest -q`.

## The approval gate: what it guarantees and what it does not

The gate is in [`shilpsaathi/gate/`](./shilpsaathi/gate/). Within the application:

- A listing is published only with an Approved record from the artisan who owns it, for that exact version and content. SQL triggers check this again, so an insert straight into the published table is refused without such a record.
- The public page shows the content stored in the approval record.
- Any edit creates a new version that needs its own approval. Until then the page keeps showing the last approved version.
- An expired request cannot be approved, and approval records cannot be updated, deleted or replaced.

**Limit: write access to the database file defeats the gate.** The triggers stop application bugs and direct publishing without approval. They cannot stop a person or program that can write to `var/shilpsaathi.db`. It can remove the triggers and change any row. Even with the triggers in place, it can add rows that look like a real approval and then publish, because the database cannot tell whether a tap really came from Telegram. Approval records are not cryptographically signed and the audit log is not tamper-evident, so a forgery made this way may be impossible to detect afterwards. The database also does not recompute content hashes; only the application does. This prototype relies on the file permissions of the machine it runs on. A real deployment would need a database that restricts who can write, and tamper-evident or signed records.

Other limits:

- The gate trusts the user ID that Telegram reports. Anyone who can use the artisan's Telegram account can approve.
- The Faithfulness Guard checks that listed evidence appears in the transcript or recorded photo observations. The artisan still needs to verify that each quote supports its claim and that the photo observations are accurate.
- The demo listing and its price are made up. The price is not based on any market data.

## Known limits

- The title is checked only for blocked terms and for numbers the artisan did not say. Its other words are not traced to evidence.
- A quote that exists in the transcript does not prove that it supports the claim it is attached to. The artisan has to check this in the read-back.
- A number the artisan stated may be assigned to the wrong price field (for example hours taken as material cost). The read-back shows every price input so the artisan can catch this.
- Numbers spoken or written as words ("six hours") are not recognised, so the bot asks for them again.
- Intake sessions are kept in memory. A restart forgets open questions and the notes needed for Edit.
- The live model calls have been tried on one test item only. Gemini often returned "high demand" errors, and Groq's Tamil transcript needed a typed correction.

The planted-error eval (`uv run python -m shilpsaathi.guard.eval`) catches 13/13 planted errors and blocks 0/5 clean controls. All cases are synthetic and written by the authors, so this is not a measure of real-world accuracy.

## Demo

Run the browser demo from the repository root. It needs no Telegram login, Gemini key or internet connection after dependencies are installed.

```bash
uv sync
uv run python -m shilpsaathi.web.demo
```

Open [the local demo](http://127.0.0.1:8000) and choose the palm-leaf basket, handloom cotton saree or terracotta planter. Play the fictional maker's voice note, generate the sample draft and inspect the claim evidence. On the basket, **Edit to 7 hours** updates the cost floor from ₹480 to ₹540 and creates a fresh version for approval. **Reject** keeps the draft private. **Approve & publish** opens access to the buyer page, QR code and approval audit.

The browser demo uses prepared model output and sample costs. Its database and media live in `var/demo/`, separate from the Telegram prototype. If port 8000 is busy, pass `--port 8001` and open that port instead. If serving the demo through an external URL, pass that URL with `--public-base-url` so the QR code uses it.

## Assumptions we still need to validate

- Artisans (or a household proxy) are comfortable with voice notes on a chat app.
- Usable market comparables can be sourced legally and reliably.
- Speech-to-text quality holds up for real regional accents and noisy environments.
- Buyers will trust a maker-approved listing and story over a plain one.

## Roadmap

Field validation with real artisans, live comparables pipeline, cooperative admin dashboard, open-network seller integration, UPI payment links with maker-approved payee, document-verified provenance tiers, logistics.

## How this fits the existing ecosystem

ShilpSaathi is not another marketplace. It is the voice-first agent that creates a faithful listing and a defensible price, and it is designed to feed existing channels such as open-network marketplaces later.

## References

Context sources. Figures are as reported by these sources and have not been independently verified by us.

- India Development Review (Jan 2023), "Indian artisans are still missing from e-commerce platforms": https://idronline.org/article/ecosystem-development/indian-artisans-are-still-missing-from-e-commerce-platforms/
- Alliance Magazine, on handicraft e-commerce and the Open Network for Digital Commerce: https://alliancemagazine.org/?p=322995
- Sattva, "Crafting the E-Commerce Path for Artisans with the Open Network for Digital Commerce": https://www.sattva.co.in/ski/crafting-the-e-commerce-path-for-artisans-with-the-open-network-for-digital-commerce/
- Office of the Development Commissioner (Handicrafts), Indian Handicraft Portal: http://indian.handicrafts.gov.in

## License

Copyright 2026 Prabhu Siddarth. Licensed under the [Apache License 2.0](./LICENSE).
