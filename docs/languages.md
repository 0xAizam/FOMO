# Languages: English and Persian

* **Dashboard** - the `فا` / `EN` button in the header switches the whole page. Persian mirrors the layout right-to-left (tables, tabs, the side drawer, the bottom bar);
  English stays left-to-right. Numbers, addresses, tickers and charts always stay left-to-right. The choice is remembered in the browser; inside Telegram the app starts in the
  language of the person's Telegram account. Interface text comes from a phrase table plus patterns for the sentences the backend writes (pick reasons, post-mortems);
  an unknown sentence is shown in English rather than guessed.
* **Telegram** - `/lang` lets each chat choose. In Persian: help, `/picks`, `/history`, `/good`, new-pick messages and pick results (with the full story) are translated and
  right-aligned. Other alerts (smart-money, whale, lifecycle ...) are still sent in English.
* Tests: `tests/unit/test_persian.py`.
