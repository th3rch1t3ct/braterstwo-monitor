
name: Kolekcja Waldorffa – wolne miejsca
 
on:
  schedule:
    # GitHub liczy czas w UTC. Dwa warianty: zimowy (UTC+1) i letni (UTC+2).
    # Skrypt sam pomija wariant, który nie pasuje do bieżącego czasu w Warszawie,
    # więc sprawdzanie jest zawsze ok. 8:07, 11:07, 14:07, 17:07, 20:07 czasu warszawskiego.
    - cron: "7 7,10,13,16,19 * * *"
    - cron: "7 6,9,12,15,18 * * *"
  workflow_dispatch:
    inputs:
      test_notify:
        description: "Wyślij testowe powiadomienie nawet bez wolnych miejsc"
        type: boolean
        default: true
 
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install requests beautifulsoup4
      - run: python check_waldorffa.py
        env:
          BRATERSTWO_EMAIL: ${{ secrets.BRATERSTWO_EMAIL }}
          BRATERSTWO_PASSWORD: ${{ secrets.BRATERSTWO_PASSWORD }}
          NTFY_TOPIC: ${{ secrets.NTFY_TOPIC }}
          SCHEDULE: ${{ github.event.schedule }}
          TEST_NOTIFY: ${{ github.event.inputs.test_notify == 'true' && '1' || '0' }}
