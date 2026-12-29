# MeshBus: pierwsze uruchomienie

Instrukcja dla osoby, która dostała gotowe urządzenie z etykietą.

## Podłączenie

1. **Najpierw przykręć antenę**, dopiero potem podłącz zasilanie. Nadawanie bez anteny może zniszczyć radio.
2. Podłącz zasilacz i poczekaj 2 minuty.
3. W telefonie połącz się z siecią Wi-Fi `MeshBus-XXXX`. Hasło jest na etykiecie, możesz też zeskanować kod QR.
4. Strona otworzy się sama. Jeśli nie, wpisz w przeglądarce `http://10.42.0.1`.
5. Wybierz domowe Wi-Fi, wpisz hasło i naciśnij **Połącz**. Sieć `MeshBus-XXXX` zniknie.
6. Wróć do domowego Wi-Fi i otwórz `http://meshbus-XXXX.local`. Zaloguj się hasłem z etykiety.
7. Zmień hasła na własne: panelu w **Ustawienia → Urządzenie**, serwisowe poleceniem `ssh -t LOGIN@meshbus-XXXX.local passwd`.

Jeśli po 2 minutach sieć `MeshBus-XXXX` pojawi się znowu, hasło do Wi-Fi było błędne. Powtórz kroki 3–5.

## Liczniki

1. Otwórz zakładkę **Liczniki**. Na liście pojawiają się liczniki w zasięgu, niektóre dopiero po kilku godzinach.
2. Znajdź numer ze swojego licznika i naciśnij **Dodaj**.
3. Wpisz nazwę i klucz AES. Klucz podaje dostawca prądu, wody lub gazu, zwykle na wniosek. Jeśli licznik nie szyfruje
   danych, zostaw to pole puste.

### Statystyki okolicy

W zakładce **Liczniki** możesz włączyć **Woda w okolicy**. MeshBus co 2 godziny policzy, ile wodomierzy w zasięgu da się
odczytać, jaka jest suma, średnia i mediana ich stanów oraz ile wody zużyto w 2 godziny. Wyniki pojawią się też w Home
Assistant. Urządzenie nie pokazuje, nie zapisuje i nie wysyła odczytów pojedynczych liczników.

## Meshtastic

1. Otwórz zakładkę **Meshtastic** i naciśnij **Wczytaj ustawienia**.
2. Wpisz nazwę węzła, wybierz region `EU_868` i tryb sieci taki jak u innych w okolicy (np. `LONG_FAST` albo `MEDIUM_FAST`).
3. Zaznacz, że antena jest podłączona, i zapisz.

## Home Assistant

Panel ma zakładkę **Home Assistant** z przyciskami, które prowadzą przez te same kroki.

1. Otwórz **Ustawienia → Marketplace**, naciśnij **Dodaj z linku** i wklej `https://github.com/dampud/meshbus`.
   Marketplace jest częścią Home Assistant od wersji 2026.11.
2. Otwórz **MeshBus** i naciśnij **Pobierz**.
3. Uruchom Home Assistant ponownie.
4. Wejdź w **Ustawienia → Urządzenia oraz usługi**. Urządzenie będzie w sekcji *Wykryto*. Wpisz hasło z etykiety.
5. Jeśli się nie pojawi, dodaj integrację MeshBus ręcznie i podaj adres IP z panelu.

## Pomoc agenta AI (np. Claude)

W repozytorium jest plik [AGENTS.md](../AGENTS.md). Mówi agentowi, jak połączyć się z urządzeniem, co mu wolno i jak szukać usterek.

1. Na komputerze w tej samej sieci pobierz repozytorium i uruchom w nim Claude Code:
   ```sh
   git clone https://github.com/dampud/meshbus
   cd meshbus
   claude
   ```
2. W drugim oknie terminala, w tym samym katalogu, daj agentowi dostęp do panelu. Hasło wpisujesz sam, agent go nie zobaczy:
   ```sh
   tools/meshbus-pair meshbus-XXXX.local
   ```
3. Napisz, czego potrzebujesz, na przykład:
   - „Sprawdź, czy moje urządzenie MeshBus działa”.
   - „Pomóż mi znaleźć i dodać mój wodomierz”.
   - „Połącz MeshBus z moim Home Assistant i zrób alert, gdy przestanie nadawać”.

Haseł i kluczy AES nie wklejaj do rozmowy. Wpisuj je w panelu albo w Home Assistant.

## Aktualizacje

Urządzenie raz na dobę sprawdza, czy jest nowa wersja. Zainstalujesz ją w panelu (**Ustawienia → Aktualizacje**) albo w Home
Assistant. Możesz też włączyć instalowanie w nocy. Jeśli nowa wersja nie ruszy, urządzenie wróci do poprzedniej. Integrację w
Home Assistant aktualizuje osobno Marketplace.

## Gdy coś nie działa

Otwórz zakładkę **Stan**: pokazuje, co się zepsuło i co zrobić. Po zmianie routera lub hasła do Wi-Fi poczekaj ok. 12 minut.
Urządzenie znów otworzy na 5 minut sieć `MeshBus-XXXX`.

### Przycisk na obudowie

Dioda przycisku miga podczas przytrzymywania. Polecenie wykona się po puszczeniu.

| Przytrzymaj | Dioda | Co się stanie |
|---|---|---|
| 5 sekund | miga wolno | Na 15 minut otworzy się sieć `MeshBus-XXXX`. Nic się nie kasuje. |
| 15 sekund | miga szybko | Reset fabryczny: znikają Wi-Fi, liczniki, klucze i ustawienia Meshtastic. Wraca hasło z pierwotnej etykiety. |

Po 30 sekundach dioda gaśnie i nic się nie dzieje. Tak możesz się wycofać.

### Urządzenie znika albo samo się restartuje

Najczęściej winny jest zasilacz lub kabel.

1. Gdy urządzenie zniknie, **najpierw spójrz na diody** na płytce, a dopiero potem je odłączaj:
   - czerwona nie świeci: brak zasilania,
   - czerwona świeci, zielona nigdy nie miga: urządzenie się zawiesiło albo nie czyta karty,
   - czerwona świeci, zielona czasem miga: urządzenie działa, a problem jest w Wi-Fi lub routerze.
2. Podłącz inny zasilacz **5 V / 3 A z innym kablem**, prosto do gniazdka. Ładowarka do laptopa lub konsoli ma dużo watów przy
   9–20 V, ale urządzenie używa tylko 5 V. Sprawdź na niej wiersz `5V`.
3. Porusz lekko wtyczką. Jeśli czerwona dioda mruga, wtyczka lub gniazdo ma luz.
4. Zaloguj się przez SSH i uruchom `meshbus-diagnose`. Pokaże nagłe wyłączenia, spadki napięcia, błędy karty i utraty sieci.
5. Po naprawie uruchom `meshbus-diagnose --test 30`. To pół godziny pełnego obciążenia.

Jeśli zgłaszasz błąd, dołącz dziennik z **Ustawienia → Urządzenie**.
