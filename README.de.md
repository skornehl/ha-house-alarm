# House Alarm

[![Marketplace: eigenes Repository](https://img.shields.io/badge/Marketplace-Custom-41BDF5?style=for-the-badge&logo=homeassistant&logoColor=white)](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)
[![Release](https://img.shields.io/github/v/release/skornehl/ha-house-alarm?style=for-the-badge&color=6366F1)](https://github.com/skornehl/ha-house-alarm/releases)
[![Home Assistant 2026.1+](https://img.shields.io/badge/Home%20Assistant-2026.1%2B-18BCF2?style=for-the-badge&logo=homeassistant&logoColor=white)](https://www.home-assistant.io/)
[![Checks](https://img.shields.io/github/actions/workflow/status/skornehl/ha-house-alarm/validate.yml?branch=main&style=for-the-badge&label=checks)](https://github.com/skornehl/ha-house-alarm/actions/workflows/validate.yml)
[![License](https://img.shields.io/github/license/skornehl/ha-house-alarm?style=for-the-badge&color=9333EA)](LICENSE)
![AI assisted](https://img.shields.io/badge/AI-assisted-8B5CF6?style=for-the-badge)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-yellow?style=for-the-badge&logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/skornehl)
[![PayPal](https://img.shields.io/badge/PayPal-support-blue?style=for-the-badge&logo=paypal&logoColor=white)](https://paypal.me/Kornehl)

[English](README.md) | **Deutsch**

Eine Alarmanlage für Home Assistant, die du mit dem Türschloss scharf schaltest.

- **Tür abschließen** schaltet scharf, **aufschließen** schaltet unscharf.
- **Jemand ist zu Hause**: stiller Alarm (nur Push). **Niemand ist zu Hause**:
  lauter Alarm (Push und Sirene).
- **Wasser, Rauch, Kohlenmonoxid, Gas und Hitze** sind immer scharf. Push,
  Sirene und Quittieren funktionieren bei ihnen genauso.
- Der Alarm-Push bleibt auf dem Handy und kommt wieder, wenn du ihn wegwischst
  (Android). Der Knopf **Alarm aus** quittiert den Alarm (Sirene aus, Push weg), schaltet
  das Haus aber nie unscharf.

House Alarm nutzt Entitäten, die du schon hast: ein Schloss, Personen, Tür- und
Fensterkontakte, Wasser-, Rauch- und andere Melder, eine Sirene und Handys mit
der Companion App. Eigene Hardware bringt es nicht mit.

## Anwendungsfälle

- Die Haustür schließt sowieso jeder ab. Niemand muss an ein Panel oder einen
  Code denken.
- Geht nachts ein Fenster auf, während oben jemand schläft, soll ein Push
  kommen und keine Sirene. Ist niemand zu Hause, soll die Sirene losgehen.
- Ein Wasser- oder Rauchalarm soll die richtigen Handys erreichen, wiederkommen,
  bis jemand etwas tut, und ein Skript starten (Durchsagen, Licht).
- All das lässt sich testen, ohne die Nachbarn zu erschrecken: mit Testmodus und
  Probealarm.

## So entscheidet House Alarm

| Ereignis | Ergebnis |
|---|---|
| Tür abgeschlossen | Ausgangsverzögerung, dann je nach Anwesenheit scharf *zu Hause* oder *abwesend* |
| Anwesenheit ändert sich, während scharf ist | Wechselt zwischen *zu Hause* und *abwesend* |
| Eingangsweg (Haustür) geht auf | Eingangsverzögerung; wer in dieser Zeit aufschließt, schaltet unscharf |
| Tür oder Fenster geht auf | Alarm |
| Bewegung innen | Alarm, nur scharf *abwesend* oder im *Urlaub* (siehe *Melder je Modus*) |
| Tür während eines Alarms aufgeschlossen | Der Alarm bleibt an; der Push sagt, dass aufgeschlossen wurde |
| **Alarm aus** im Push | Quittiert: Sirene aus, Push weg, weiter scharf |
| Wasser, Rauch, Kohlenmonoxid, Gas oder Hitze erkannt | Alarm, ob scharf oder nicht |

- Türen und Fenster, die beim Abschließen offen sind, nennt ein Push. Sie
  bleiben ausgenommen, bis sie schließen. Geht eines während der
  Ausgangsverzögerung auf und ist am Ende noch offen, wird es dann genannt.
  Ebenso ein Melder, der bei scharfer Anlage dazukommt und offen ist.
- Anwesenheit: Jemand ist zu Hause, wenn eine der gewählten Personen `home` ist
  oder eine weitere Anwesenheitsquelle das sagt. `unknown` und `unavailable`
  zählen als abwesend. Im Zweifel ist der Alarm also laut.
- Nach **Alarm aus** bleibt das Haus scharf. Was noch offen ist, bleibt
  ausgenommen, bis es schließt. Ein Push nennt es, falls das noch keiner getan
  hat. Alles andere löst neu aus.
- Ein Alarm, den jemand von Hand auslöst (Aktion
  `alarm_control_panel.alarm_trigger`), während das Haus unscharf ist, lässt es
  nach **Alarm aus** unscharf, auch hinter abgeschlossener Tür. Wird die Tür
  während des Alarms abgeschlossen, schaltet das danach wie immer scharf.
- Ein Melder für Wasser, Rauch, Kohlenmonoxid, Gas oder Hitze, der nach **Alarm
  aus** weiter meldet, löst erst neu aus, wenn er einmal nichts gemeldet hat.
  Das gilt auch, wenn er zwischendurch nicht antwortet, zum Beispiel bei einem
  Neustart. Erst wenn er länger als 15 Minuten nicht geantwortet hat, löst er
  wieder aus: Dann weiß niemand, ob es noch dasselbe Leck oder Feuer ist. Die
  Zeit, in der Home Assistant aus war, zählt mit. Andere Melder der Art lösen
  sofort aus. **Alarm aus** im Testmodus zählt nur, bis der Testmodus vorbei ist.
- Ein Gerät löst einen Alarm nur einmal aus: Zwei Melder desselben
  Wassersensors zählen einmal, und meldet dasselbe Gerät noch einmal, ändert
  sich höchstens der Push.
- **Ein weiteres Gerät während eines Alarms, den niemand quittiert hat**, kommt
  zum Alarm dazu, und der Push wird erneut gesendet. Ist die Sirenenzeit des
  Alarms um, starten auch Sirene, Skript und `house_alarm_triggered` noch einmal:
  Ein Fehlalarm am Morgen macht den Einbruch am Abend nicht stumm. Ohne Sirene
  zählt dieselbe Zeit. Nicht, solange der Testmodus an ist.
- **Wer zu so einem Alarm heimkommt**, hat wie sonst die Eingangsverzögerung:
  Die Haustür startet erst sie, und Bewegung wartet mit. Schließt in der Zeit
  jemand auf oder ist jemand zu Hause, bleibt die Sirene still, egal was zuerst
  gemeldet wird. Sonst startet der Alarm neu. Ein Fenster startet ihn immer
  sofort neu, Bewegung ohne die Haustür auch.
- Solange danach jemand zu Hause oder die Tür aufgeschlossen ist, starten
  Haustür und Bewegung nichts neu. Nach dem Abschließen gilt noch die
  Ausgangsverzögerung, dann können sie es wieder, einmal je Heimkommen. Mit
  *Aufschließen braucht jemanden zu Hause* reicht Aufschließen allein nicht.
- Drück also nach einem Fehlalarm **Alarm aus**: Aufschließen beendet keinen
  Alarm. Sonst bleibt die Sirene still, wenn ein Einbruch durch genau dieses
  Fenster kommt, oder durch die Haustür, während jemand zu Hause ist.
- Ist das Schloss kurz nicht erreichbar oder blockiert, wird weder scharf noch
  unscharf geschaltet. Nur ein Wechsel zwischen abgeschlossen und aufgeschlossen
  zählt.

### Nacht und Urlaub

Schloss und Anwesenheit wählen nur zwischen *zu Hause* und *abwesend*. *Nacht*
und *Urlaub* schärfst du am Panel oder per Automation mit den Aktionen
`alarm_control_panel.alarm_arm_night` und `alarm_arm_vacation`.

| Modus | Wie | Unterschied |
|---|---|---|
| Nacht | *zu Hause*: Verzögerungen, Sirenen-Schalter, Texte | Eigene Auswahl der Melder |
| Urlaub | *abwesend*: Verzögerungen, Sirenen-Schalter, Texte, *Aufschließen braucht jemanden zu Hause* | Eigene Auswahl der Melder |

- Beide bleiben, bis die Tür aufgeschlossen oder am Panel entschärft wird.
  Anwesenheit und das Zeitfenster zu Hause ändern sie nicht. Schließt du die
  Tür neu ab, wird *zu Hause* oder *abwesend* scharf.

### Melder je Modus

Jede Tür, jedes Fenster und jeden Bewegungsmelder kannst du in einzelnen Modi
auslassen, zum Beispiel das Schlafzimmerfenster zu Hause und nachts. Stellst du
nichts ein, zählen Türen und Fenster in jedem Modus, Bewegung nur *abwesend*
und im *Urlaub*.

- Ein Melder, der nicht zählt, löst keinen Alarm aus, wird beim Schärfen nicht
  genannt und nicht als gestört gemeldet.
- Wechselt der Modus (die letzte Person geht, während die Tür abgeschlossen
  ist) und zählt dadurch ein Melder, der schon offen ist, bleibt er
  ausgenommen, bis er schließt. Ein Push nennt ihn, wie beim Schärfen. Das gilt
  nicht für Melder, die von selbst zurückgehen: Geräteklasse motion, moving,
  occupancy, presence, sound oder vibration.

### Bestätigung durch mehrere Melder (optional)

Die Melder einer Gruppe lösen erst dann Einbruchalarm aus, wenn mehrere von
ihnen innerhalb einer bestimmten Zeit auslösen, zum Beispiel zwei
Bewegungsmelder innerhalb einer Minute.

- Einer allein gibt keinen Alarm und keinen Push. Er steht unter *Aktivität*
  (Event-Entität, Typ `unconfirmed`), löst das Event `house_alarm_unconfirmed`
  aus und bleibt ausgenommen, bis er schließt. Auf dem Handy erfährst du davon
  nichts.
- Liegt mehr Zeit dazwischen, bestätigen sich zwei Melder nie, auch wenn beide
  Fenster noch offen sind.
- Geräte zählen, nicht Entitäten: Zwei Kontakte eines Fensters zählen einmal.
- Können zu wenige Melder einer Gruppe auslösen, reichen die übrigen. Nicht
  bestätigen kann ein Melder, der im Modus nicht zählt, beim Schärfen offen war
  (der Push nennt ihn) oder nicht antwortet.
- Eingangsweg und Bewegung bestätigen sich mit der Eingangsverzögerung. Ist
  eine Tür oder ein Fenster dabei, geht der Alarm sofort los.
- Läuft schon ein Alarm, kommen Melder einer Gruppe ohne Bestätigung dazu. Die
  Sirene starten sie erst neu, wenn mehrere sich bestätigen.
- Nur für Türen, Fenster und Bewegung, nie für Wasser, Rauch und die anderen
  Melder.

### Melder, die nicht mehr antworten (optional)

Antwortet ein Melder nicht, ist das normalerweise eine Störung: ein Push, kein
Alarm. Melder, die du unter **Alarm, wenn sie nicht mehr antworten** wählst,
lösen stattdessen nach derselben Zeit Einbruchalarm aus, wenn sie bei scharfer
Anlage wegfallen.

- Der Push sagt, dass der Melder nicht mehr antwortet. Dieser Text ist
  eingebaut, auch wenn du den Einbruchstext geändert hast.
- Es bleibt bei einer Störung nach einem Neustart oder Neuladen von Home
  Assistant, House Alarm oder der Integration des Melders, wenn der Melder beim
  Schärfen schon weg oder offen war, und wenn in einer Gruppe zur Bestätigung
  kein zweiter dazukommt.

### Zeitfenster zu Hause (optional)

Mit **Zu Hause scharf ab** und **Zu Hause scharf bis**, zum Beispiel 22:00 bis
06:00, wird das Haus nur in dieser Zeit *zu Hause* scharf. Ist niemand zu Hause,
entscheidet allein das Schloss, zu jeder Zeit.

| Ereignis | Ergebnis |
|---|---|
| Tür abgeschlossen, jemand zu Hause, außerhalb des Zeitfensters | Nicht scharf: *Bereitschaft* (Sensor Status), das Panel zeigt unscharf |
| Zeitfenster beginnt, Tür abgeschlossen, jemand zu Hause | Ausgangsverzögerung für zu Hause, dann scharf *zu Hause* |
| Zeitfenster endet | Scharf *zu Hause* wird ohne Push unscharf. Nicht, wenn am Panel oder per Aktion geschärft wurde, und nicht während eines Alarms |
| Bereitschaft und niemand mehr zu Hause (von außen abgeschlossen, das Handy war noch im WLAN) | Ausgangsverzögerung für abwesend, dann scharf *abwesend* |
| Scharf *abwesend*, jemand kommt heim, außerhalb des Zeitfensters | Bereitschaft. Mit **Aufschließen braucht jemanden zu Hause** schaltet Anwesenheit allein nicht unscharf: scharf *zu Hause* bis zum Aufschließen, wie ohne Zeitfenster |
| Neustart über Beginn oder Ende des Zeitfensters | Wird beim Start nachgeholt, wie die Verzögerungen |

Es gelten Ortszeiten, auch bei Sommer- und Winterzeit. Quittierst du einen
Alarm, nachdem das Zeitfenster geendet hat, geht das Haus in Bereitschaft. Auf
den Testmodus wirkt das Zeitfenster nicht.

### Tür abschließen (optional)

House Alarm kann das Schloss abschließen lassen. Dafür gibt es zwei Schalter,
beide sind ab Werk aus:

| Option | Was sie macht |
|---|---|
| Beim Scharfschalten abschließen | Von Hand geschärft (Panel, Karte, Aktion oder MQTT), in jedem Modus: Das Schloss schließt am Ende der Ausgangsverzögerung ab |
| Zur Startzeit abschließen | Das Zeitfenster beginnt, jemand ist zu Hause und die Tür ist nicht abgeschlossen: Das Schloss schließt ab, und das schärft wie immer *zu Hause*. Ist schon von Hand geschärft, schließt es nur ab |

- Es bekommt den Befehl einmal, und nur wenn es `unlocked` meldet. Aufschließen
  lässt House Alarm nie. Ist es in dem Moment in Bewegung (Falle, Aufschließen,
  Abschließen), bekommt es den Befehl, sobald es `unlocked` meldet, innerhalb von
  30 Sekunden.
- Sein `locked` schärft nichts, auch nicht, wenn jemand entschärft hat, während
  es sich noch dreht. Das gilt 2 Minuten lang, oder bis es von `locking` zurück
  auf `unlocked` geht; danach zählt Abschließen wie ein Schlüssel.
- Nicht, solange ein Melder des Eingangswegs offen ist, egal an welcher Tür.
  Schließt du die Tür danach, wird sie nicht nachträglich abgeschlossen. Ohne
  einen solchen Melder weiß House Alarm nicht, ob die Tür offen ist, und lässt
  abschließen.
- Ist die Tür offen oder klemmt das Schloss, antwortet es nicht, meldet es einen
  Fehler oder nicht innerhalb von 30 Sekunden `locked`, sagt das ein einziger
  Push, und `house_alarm_not_locked` wird ausgelöst. Ein zweiter Versuch folgt
  nicht. Von Hand geschärft, bleibt das Haus scharf; zur Startzeit bleibt es, wie
  es war.
- Meldet das Schloss in diesen 30 Sekunden wieder `unlocked`, schaltet das
  unscharf wie jedes Aufschließen, und auch das sagt ein Push: Es kann das Schloss
  selbst gewesen sein.
- Hinter einer nicht abgeschlossenen Tür kann Aufschließen nicht entschärfen, und
  wer sie öffnet, startet die Eingangsverzögerung oder den Alarm. Entschärfe dann
  am Panel oder an der Karte.
- Nie nach einem Neustart oder Neuladen, auch nicht, wenn die Ausgangsverzögerung
  noch lief oder das Zeitfenster gerade begonnen hat. Bei der
  Ausgangsverzögerung sagt das ein Push.
- Nicht, wenn ein scharfes Haus den Modus wechselt, nicht nach **Alarm aus** und
  nicht, wenn ein weiterer Alarmbereich an seinem eigenen Panel geschärft wird.
- **Auch im Testmodus wird abgeschlossen:** Das ist kein Alarm.
- House Alarm speichert keinen Code für das Schloss. Braucht deines einen, trag
  ihn in Home Assistant als *Standardcode* des Schlosses ein.
- Wer in dem Moment draußen ist, braucht einen Schlüssel.

### Alarmbereiche (optional)

Ein Teil des Grundstücks mit eigenem Panel, zum Beispiel die Garage, ein
Schuppen oder eine Einliegerwohnung. Ohne weiteren Alarmbereich ändert sich
nichts: House Alarm ist dann der **Hauptbereich** mit Türschloss, Anwesenheit
und allen Meldern.

Jeder weitere Alarmbereich hat eigene Türen, Fenster und Bewegungsmelder und
wird auf eine von zwei Arten geschärft:

| Schärfen | Was passiert |
|---|---|
| Zusammen mit dem Haus | Abschließen, das Hauptpanel, Anwesenheit und das Zeitfenster zu Hause schärfen und entschärfen ihn mit, mit seinen eigenen Verzögerungen. Am eigenen Panel lässt er sich trotzdem einzeln schärfen und entschärfen |
| Nur von Hand oder per Automation | Nur das eigene Panel. Tür, Anwesenheit und Zeitfenster haben keinen Einfluss |

- **Einbruchalarme gelten je Alarmbereich**: Ein Alarm in der Garage hat seinen
  eigenen Push, und **Alarm aus** dort lässt einen im Haus in Ruhe. Andere
  Alarmbereiche bleiben scharf, wie sie sind.
- **Wasser, Rauch und die anderen Melder, die Sirene, die Skripte, der
  Testmodus und der Code gehören zum ganzen Haus.** Die Sirene verstummt, sobald
  kein Alarmbereich sie mehr braucht.
- Wird das Haus *abwesend* scharf, nennt der Push jeden Alarmbereich, den du von
  Hand schärfst und der noch unscharf ist. Er wird nicht mitgeschärft.
- **Aufschließen braucht jemanden zu Hause** gilt nur für den Hauptbereich: Nur
  er hat die Eingangsverzögerung und den Alarm für die Tür. Ein Alarmbereich,
  der mitläuft, bleibt scharf, bis jemand zu Hause ist oder das Hauptpanel
  entschärft wird.
- Was beim Schärfen zu sagen ist, kommt in einem Push je Handy, auch bei
  mehreren Alarmbereichen.

## Unterstützte Geräte

Alles, was Home Assistant als eines davon zeigt:

| Aufgabe | Entitäten |
|---|---|
| Türschloss | `lock` (`locked`, `unlocked`, `open`, `jammed`) |
| Anwesenheit | `person`; weitere Quellen: `device_tracker`, `binary_sensor`, der WLAN-Sensor der Companion App |
| Türen, Fenster, Bewegung | `binary_sensor` |
| Wasser | `binary_sensor` mit Geräteklasse `moisture` oder `safety` |
| Rauch | `binary_sensor` mit Geräteklasse `smoke` |
| Kohlenmonoxid, Gas, Hitze | `binary_sensor` mit Geräteklasse `carbon_monoxide`, `gas`, `heat` |
| Sirene | `siren` (Ton, Dauer und Lautstärke, wenn sie das kann) |
| Handys | Geräte der Integration **Mobile-App** (Companion App von Home Assistant, Android oder iOS) |

## Installation

1. Das Repository hinzufügen und **House Alarm** installieren:
   - **Ab Home Assistant 2026.11 (Marketplace):** **Einstellungen →
     Marketplace → Über Link hinzufügen**, `skornehl/ha-house-alarm` eingeben,
     **Hinzufügen** wählen, dann das Repository öffnen und **Installieren**
     wählen. Über einen Link hinzugefügte Repositorys brauchen eine Verbindung
     zu GitHub, auch um Updates zu finden.
   - **Vor 2026.11 (HACS):** `https://github.com/skornehl/ha-house-alarm` als
     benutzerdefiniertes Repository hinzufügen (Kategorie *Integration*) und
     installieren.
2. Home Assistant neu starten, wenn es dazu auffordert (bei HACS immer).
3. **Einstellungen → Geräte & Dienste → Integration hinzufügen → House Alarm.**

Home Assistant 2026.1 oder neuer. Ein House Alarm je Home Assistant.

### Einrichtung

| Feld | Bedeutung |
|---|---|
| Türschloss | Abgeschlossen heißt scharf, aufgeschlossen unscharf |
| Personen | Ist eine davon zu Hause, ist der Alarm still |
| Eingangsweg | Meist die Haustür; Öffnen startet die Eingangsverzögerung |
| Türen und Fenster | Lösen sofort aus |

Alles Weitere steht in den Einstellungen. Diese vier änderst du später dort oder
über **⋮ → Neu konfigurieren**.

## Konfiguration

**Einstellungen → Geräte & Dienste → House Alarm → Konfigurieren** (das Zahnrad)
öffnet die Einstellungsseite, nur für Administratoren. Beim Speichern lädt die
Integration neu; ihr Zustand bleibt erhalten.

Die Tabellen unten nennen die Namen aus dem Dialog, den das Zahnrad vorher
geöffnet hat. Die Seite hat dieselben Optionen, manche mit kürzeren Namen.

### Einstellungsseite

- *Übersicht* sagt, was du vor dem Ende des Testmodus ansehen solltest: Handys,
  die Sirene und Melder, die nicht antworten. Beim Beenden fragt sie erst nach
  und warnt, wenn ein Alarm läuft oder ein Melder gerade meldet.
- *Melder*, *Alarme*, *Schärfen* und *Mehr* enthalten alle Optionen. Vor
  **Speichern** wird nichts geschrieben, und dann nur, was geändert wurde. Was
  noch nicht gespeichert ist, ist auch noch da, wenn du die Seite verlässt und
  zurückkommst, bis der Browser neu lädt.
- Hat inzwischen jemand anders gespeichert, wird nichts überschrieben: Die Seite
  sagt es, behält deine Änderungen und zeigt, was ihr beide geändert habt.
- Ein Melder, der in Home Assistant fehlt, ist markiert und bleibt, bis du ihn
  entfernst.
- *Bereiche & Benutzer* legt sie an, ändert und löscht sie. Jeder hat eine Karte
  mit eigenem **Speichern**. Löschen fragt vorher und sagt, was mitgeht.
- Ein Code ist beim Eintippen verdeckt und wird nie wieder angezeigt. Was du
  getippt hast, ist vergessen, sobald es gespeichert ist, du die Karte zuklappst
  oder woanders hingehst.
- Unter **⋮ → Neu konfigurieren** gibt es den Schalter *Das Zahnrad öffnet die
  Einstellungsseite*. Ausgeschaltet öffnet das Zahnrad den Dialog mit seinem
  Menü, wie vorher. Das tut es auch, wenn die Seite nicht eingerichtet werden
  konnte.

### Schloss, Anwesenheit und Verzögerungen

| Option | Standard | Bedeutung |
|---|---|---|
| Türschloss, Personen | – | Wie bei der Einrichtung |
| Weitere Anwesenheitsquellen | – | Zählen ebenfalls als jemand zu Hause: ein Device-Tracker mit `home`, ein Binärsensor, der `on` ist, oder ein WLAN-Sensor der Companion App in einem der Heim-WLANs. Ein Router-Tracker an einer Person geht auch ohne das |
| Heim-WLAN-Namen | – | Für WLAN-Sensoren unter den Anwesenheitsquellen |
| Ausgangsverzögerung (jemand / niemand zu Hause) | 0 s / 30 s | Nach dem Abschließen, bis die Anlage scharf ist |
| Eingangsverzögerung (jemand / niemand zu Hause) | 0 s / 30 s | Wie lange der Eingangsweg offen sein darf |
| Aufschließen braucht jemanden zu Hause | aus | Ist niemand zu Hause, startet Aufschließen nur die Eingangsverzögerung, oder es lässt die laufen, die die Tür gestartet hat. Unscharf wird es erst, wenn jemand zu Hause ist, oder mit dem Code. Das schützt davor, dass nach einem Einbruch von innen aufgeschlossen wird. Dafür gibt es einen Alarm, wenn jemand heimkommt, dessen Handy nicht erkannt wird |
| Beim Scharfschalten abschließen | aus | Siehe *Tür abschließen (optional)* |
| Zu Hause scharf ab / bis | – | Das Zeitfenster zu Hause, siehe *So entscheidet House Alarm*. Beide oder keine; leer schärft wie bisher bei jedem Abschließen |
| Zur Startzeit abschließen | aus | Nur mit den beiden Uhrzeiten, siehe *Tür abschließen (optional)* |

### Melder

Eingangsweg, Türen und Fenster, Innen (Bewegung), Wasser, Rauch, Kohlenmonoxid,
Gas und Hitze. Ein Melder darf nur in einer Liste stehen.

### Melder je Modus

Auf der Einstellungsseite hat jeder Melder einen Knopf je Modus. Der Dialog hat
vier Listen mit den Meldern, die zu Hause, nachts, abwesend und im Urlaub
**nicht** zählen. Ein Melder, der später dazukommt, zählt wie in seiner Liste
üblich (*Innen* nur abwesend und im Urlaub).

### Bestätigung durch mehrere Melder

Bis zu drei Gruppen: die Melder, wie viele Geräte auslösen müssen (2 oder mehr)
und innerhalb von wie vielen Sekunden. Ein Melder darf nur in einer Gruppe
stehen.

### Kohlenmonoxid, Gas und Hitze

Jedes ist eine eigene Art, weil jeweils etwas anderes zu tun ist: Bei
Kohlenmonoxid raus an die frische Luft, bei Gas kein Feuer und keine Schalter,
bei Hitze kann es brennen. Darum hat jede Art ihren eigenen Text, ihr Skript,
ihre Handys, ihre Sirene und ihr Ende.

- Ihre Einstellungen und der Binärsensor erscheinen erst, wenn ein Melder
  gewählt ist.
- **Keine Handys gewählt**: Dann gelten die Handys für Rauchalarme, und wer dort
  quittieren darf; gibt es die nicht, die für Einbruchalarme. Ebenso, wenn es
  die gewählten Handys nicht mehr gibt. Bleibt gar keines übrig, sagt das eine
  Reparatur.
- Nur der Knopf beendet sie, außer die Einstellungen sagen etwas anderes. Sirene an,
  900 s.
- Ein Skript für Gasalarme sollte nichts schalten, auch kein Licht.
- Ist kein Melder einer Art mehr gewählt, verschwindet ihr Binärsensor. Ihre
  Einstellungen bleiben für den nächsten.

### Alarme, Störungen und Testmodus

| Option | Standard | Bedeutung |
|---|---|---|
| Wasseralarm endet | nur per Knopf | Oder auch von selbst, wenn kein Melder mehr auslöst |
| Rauchalarm endet | auch von selbst | Oder nur per Knopf |
| Kohlenmonoxid-Alarm, Gasalarm, Hitzealarm endet | nur per Knopf | Oder auch von selbst |
| Dauert höchstens | 15 min | Für Alarme, die auch von selbst enden |
| Melder ohne Antwort melden nach | 5 min | Kurze Aussetzer werden nicht gemeldet |
| Alarm, wenn sie nicht mehr antworten | – | Türen, Fenster und Bewegungsmelder, die dann Alarm statt einer Störung auslösen (siehe *So entscheidet House Alarm*) |
| Testmodus schaltet sich ab nach | 60 min | 0 lässt ihn an, bis du ihn ausschaltest (siehe *Testmodus*) |

Ein Melder, der nach einer Meldung nicht mehr antwortet, zählt als meldend, bis
er wieder „frei“ meldet: Einer, der verbrannt ist oder seine Zentrale verloren
hat, beendet den Alarm nicht.

### Push-Benachrichtigungen

| Option | Standard | Bedeutung |
|---|---|---|
| Handys je Art | – | Wer Einbruch-, Wasser-, Rauch- und die anderen Alarme bekommt |
| Dürfen quittieren, je Art | jedes Handy, das den Alarm bekommt | Wer **Alarm aus** drücken darf |
| Kritische Pushes auf iPhones, je Art | keine | Der Push klingelt mit voller Lautstärke, auch wenn das iPhone stumm oder in einem Fokus ist: wenn der Alarm beginnt und wenn er neu startet, nicht bei einer Änderung dazwischen. Nie im Testmodus und nie bei einem Probealarm. iOS muss der App kritische Hinweise erlauben |
| Empfangsbestätigung (Android) | aus | Ein Push ohne Bestätigung wird erneut gesendet, höchstens zweimal |
| Ohne Bestätigung erneut senden nach | 60 s | |

### Sirene und Skripte

| Option | Standard | Bedeutung |
|---|---|---|
| Sirene, Ton, Lautstärke | – | Ton und Lautstärke nur, wenn die Sirene das kann |
| Sirenendauer je Art | 180 s bei Einbruch und Wasser, 900 s bei den anderen | Eine Sirene ohne eigene Dauer schaltet House Alarm aus, auch nach einem Neustart. Bis sie „aus“ meldet, versucht House Alarm es erneut, mit längeren Pausen, und noch einmal, wenn sie wieder antwortet |
| Sirene je Art | an | Bei Einbruchalarmen entscheiden die Sirenen-Schalter je Modus |
| Skript je Art | – | Startet, wenn der Alarm losgeht (siehe *Hook-Skripte*) |

Bei mehreren Alarmen läuft die Sirene, bis die Zeit des letzten um ist. Danach
kann ein weiteres Gerät sie neu starten (siehe *So entscheidet House Alarm*). Ein
Probealarm lässt eine Sirene in Ruhe, die für einen echten Alarm läuft.

### Alarmbereiche

Auf der Einstellungsseite unter *Bereiche & Benutzer* oder mit **Einstellungen →
Geräte & Dienste → House Alarm → Alarmbereich hinzufügen**, danach **⋮ →
Alarmbereich ändern** für den Rest.

| Abschnitt | Bedeutung |
|---|---|
| Name, Schärfen und Melder | Eingangsweg, Türen und Fenster, Innen (Bewegung). Mindestens einer; ein Melder darf nur in einem Alarmbereich stehen |
| Verzögerungen und Ausfälle | Wie beim Haus. Ab wann ein Melder als „antwortet nicht“ zählt, stellst du beim Haus ein |
| Melder je Modus, Bestätigung durch mehrere Melder | Wie beim Haus, mit den Meldern des Alarmbereichs |
| Handys | Wer seine Einbruchalarme bekommt und quittieren darf. Leer, oder wenn es keines davon mehr gibt: die des Hauses |

- Um einen Melder zu verschieben, wähle ihn dort, wo er hin soll: Die
  Einstellungsseite sagt, wo er jetzt ist, und verschiebt ihn in einem Schritt,
  samt seinen Modi. Der Dialog kann das nicht. Nimm ihn dort zuerst aus dem
  anderen Alarmbereich heraus.
- Das Verschieben löst keinen Alarm aus, ob scharf oder nicht. Ist der Melder
  offen, bleibt er ausgenommen, bis er schließt, und ein Push nennt ihn. Eine
  Eingangsverzögerung, die er schon gestartet hat, läuft weiter: vorher
  entschärfen. Der letzte Melder eines Alarmbereichs lässt sich nicht
  verschieben: Lösche stattdessen den Alarmbereich.
- Ein neuer Alarmbereich, der mitläuft, wird sofort scharf, wenn das Haus scharf
  ist.
- Löschst du einen Alarmbereich, endet sein Alarm, und sein Gerät, seine
  Entitäten und sein Zustand verschwinden. Das übrige Haus läuft weiter.

### Push-Texte

Titel und Text je Art (Einbruch, jemand / niemand zu Hause, Wasser, Rauch und
die anderen Melder). Platzhalter: `{room}`, `{sensor}`, `{time}`, `{people}`,
`{partition}`, jeder für sich; alles andere in geschweiften Klammern wird beim
Speichern abgelehnt. Ein unveränderter Text folgt dem eingebauten in der Sprache von
Home Assistant (siehe *Sprachen*). Ein geänderter Einbruchstext gilt in jedem
Alarmbereich; der eingebaute erwähnt in weiteren Alarmbereichen die Haustür
nicht.

`{room}` ist der Bereich des Melders in Home Assistant, sonst der seines Geräts.
`{sensor}` ist der Name des Geräts, sonst der der Entität.

### Benutzer und Codes

Optional. Jeder kann einen eigenen Code haben: auf der Einstellungsseite unter
*Bereiche & Benutzer* oder mit **Einstellungen → Geräte & Dienste → House Alarm →
Benutzer hinzufügen.** Gibt es mindestens einen Benutzer, brauchen das
Entschärfen am Panel und die Aktion Quittieren einen Code. Die Tür und der Knopf
im Push brauchen keinen.

| Feld | Standard | Bedeutung |
|---|---|---|
| Name | – | Steht am Panel (`changed_by`) und in Events (`by`) |
| Code | – | Mindestens 4 Zeichen. Zwei Benutzer können nicht denselben haben. Die Panels zeigen ein Ziffernfeld, wenn alle Codes aus Ziffern bestehen |
| Code gilt | an | Aus: Der Code gilt als falsch, der Benutzer bleibt |
| Darf | alles | Schärfen, entschärfen, Alarme quittieren |
| In diesen Alarmbereichen | alle | Wer den Hauptbereich entschärfen darf, entschärft die mitlaufenden Alarmbereiche mit. Wasser, Rauch und die anderen Melder gehören zum Hauptbereich |

| Option (*Mehr*, im Dialog *Code*) | Standard | Bedeutung |
|---|---|---|
| Schärfen am Panel braucht einen Code | aus | Dann können es nur Benutzer, die schärfen dürfen, auch bei Automationen. Das Abschließen der Tür braucht keinen |

- **Nach 3 falschen Codes ist jeder Code gesperrt**, eine Minute lang, an allen
  Panels und für die Aktion. Die Handys für Einbruchalarme bekommen einen Push.
  Jede weitere Sperre in Folge verdoppelt die Zeit, bis zu einer Stunde. Nach
  einem Tag ohne Sperre beginnt es wieder bei einer Minute. Die Sperre übersteht
  Neustarts.
- **Nur der Code eines Benutzers ohne Einschränkung setzt den Zähler auf null.**
  Sonst könnte jemand mit eingeschränktem Code ihn zwischendurch eingeben und
  die anderen endlos erraten. Bis dahin zählen falsche Eingaben also zusammen,
  über Tage und von allen.
- Sind alle Benutzer ausgeschaltet, wird weiter ein Code verlangt und keiner
  gilt: Nimm die Tür oder schalte einen ein. Erst wenn du den letzten Benutzer
  löschst, ist kein Code mehr nötig.
- Ein Benutzer, der auf einen gelöschten Alarmbereich beschränkt ist, kann
  nichts mehr. Eine Reparatur sagt das.
- Codes werden als gesalzene PBKDF2-Hashes gespeichert, nie im Klartext.

Der eine Code älterer Versionen wird von selbst zum ersten Benutzer,
**Hauscode**.

### MQTT (optional)

Für Tastenfelder und andere Systeme. Standardmäßig aus; es braucht die
MQTT-Integration. Jeder Alarmbereich hat sein Topic: der Hauptbereich das aus den
Einstellungen (Standard `house_alarm`), jeder weitere eine eigene Ebene darunter.
Diese Ebene entsteht einmal aus seinem Namen und bleibt, wenn du ihn umbenennst.

| Topic | Was |
|---|---|
| `<topic>/state` | Der Zustand des Panels, retained: `disarmed`, `arming`, `armed_home`, `armed_night`, `armed_away`, `armed_vacation`, `pending`, `triggered` |
| `<topic>/command` | `ARM_HOME`, `ARM_NIGHT`, `ARM_AWAY`, `ARM_VACATION`, `DISARM`, `ACKNOWLEDGE`, als Text oder als JSON: `{"command": "DISARM", "code": "1234"}` |
| `<topic>/command/result` | Die Antwort, zum Beispiel `{"command": "DISARM", "result": "invalid_code"}`. Ergebnisse: `ok`, `code_required`, `invalid_code`, `code_locked`, `not_allowed`, `no_codes`, `not_now` (Schärfen während einer Eingangsverzögerung oder eines Alarms), `not_loaded` (House Alarm wurde gerade neu geladen: noch einmal senden), `unknown_command` |

- **Entschärfen und Quittieren brauchen hier immer einen Code**, auch ohne
  *Schärfen am Panel braucht einen Code*. Ohne Benutzer werden sie abgelehnt
  (`no_codes`).
- Schärfen braucht nur dann einen Code, wenn diese Option es verlangt. Ohne sie
  kann jeder schärfen, der an den Broker senden darf.
- **Ein anderer Modus bei scharfer Anlage zählt wie Entschärfen:** Zu Hause
  lässt die Bewegungsmelder aus. `ARM_*` für einen Alarmbereich, der nicht
  unscharf ist, braucht also einen Code, der entschärfen darf, beim Hauptbereich
  auch dann, wenn ein mitlaufender scharf ist.
- Falsche Codes zählen für dieselbe Sperre wie an den Panels.
- **Sende einen Befehl nie retained.** Ein laufendes House Alarm bekommt ihn wie
  jeden anderen und führt ihn einmal aus. Der Broker behält ihn aber samt Code,
  für jeden, der das Topic abonniert. House Alarm leert das Befehls-Topic nach
  jedem Befehl, danach ist er also weg. Kommt einer später als retained an, etwa
  beim Verbinden, wird er ignoriert und gelöscht. Eine leere Nachricht auf dem
  Befehls-Topic wird ignoriert.
- Nichts Gesendetes nennt eine Person oder wiederholt einen Code, auch nicht ein
  Befehl, den House Alarm nicht verstanden hat.
- Nach jeder Verbindung, auch nach einem Neustart des Brokers, werden die
  Zustände neu gesendet. Ein Topic, das nicht mehr benutzt wird, wird gelöscht,
  ebenso der Zustand, wenn du ihn ausschaltest, und alles, wenn du House Alarm
  entfernst.
- ACKNOWLEDGE auf einem Topic quittiert die Alarme dieses Alarmbereichs. Wasser,
  Rauch und die anderen Melder gehören zum Hauptbereich.

### Sprachen

House Alarm spricht Deutsch und Englisch.

| Was | Sprache |
|---|---|
| Pushes, Namen der Entitäten | Die von Home Assistant aus seinen Systemeinstellungen, für alle |
| Einstellungsseite, Formulare, Zustände, Meldungen, die Karte | Die im Profil jedes Benutzers |

Pushes, die Karte und die Einstellungsseite suchen jeden Text für sich: bei
`pt-BR` erst dort, dann in `pt`, dann auf Englisch. Ein Push scheitert also nie an
einem Text, der fehlt oder falsch ist; das Log nennt ihn. Beim Rest nimmt Home
Assistant gleich Englisch.

**Eine Sprache ergänzen** braucht eine Datei und keinen Code: Kopiere
`translations/en.json` in `custom_components/house_alarm` unter dem Kürzel, das
die Sprache in Home Assistant hat, zum Beispiel `fr.json`, und übersetze die
Texte darin. Namen in geschweiften Klammern wie `{room}` bleiben, wie sie sind.
Der Abschnitt `common` am Ende enthält die Texte der Pushes, mit `card_` davor
die der Karte und mit `page_` die der Einstellungsseite. Die Datei muss gültiges
JSON sein: Mit einer kaputten lädt Home Assistant House Alarm gar nicht. Ein Test
prüft das und dass nichts fehlt.

Die Alarmtexte sagen, was im Notfall zu tun ist. Lass sie bitte von jemandem
prüfen, dessen Sprache es ist. Eine Sprache, die niemand geprüft hat, ist hier
als ungeprüft gekennzeichnet.

## Testmodus

Im Testmodus nutzen Alarme keine Sirene, ihre Pushes sind als Test markiert, und
`house_alarm_triggered` hat `test: true`. Hook-Skripte laufen trotzdem. Eine
Reparatur zeigt, dass der Testmodus an ist.

Solange der Testmodus an ist, ist jeder Push von House Alarm leise: kein Ton und
keine Vibration, auf Android über einen eigenen Kanal (**House Alarm Test**,
niedrige Wichtigkeit), auf iOS als passiver Push ohne Ton. Die Pushes bleiben
mit ihrem Knopf **Alarm aus** auf dem Handy. Echte Alarme behalten den lauten
Alarmkanal. Ohne Testmodus ist auch ein **Probealarm** laut, so lässt sich der
echte Weg ausprobieren.

Er schaltet sich nach der eingestellten Zeit ab. Steht **Testmodus schaltet sich
ab nach** auf 0, bleibt er an, auch über Neustarts hinweg, bis du ihn
ausschaltest. Änderst du die Dauer, während er an ist: 0 lässt ihn an, eine Zeit
beendet ihn so lange nach der Änderung.

Endet der Testmodus, enden auch die Alarme, die in ihm ausgelöst wurden: Ihre
Pushes verschwinden, und ein Alarmbereich mit Einbruchalarm ist wieder scharf.
Wurde die Tür inzwischen aufgeschlossen, zählt das jetzt. Was dann noch meldet,
löst einen echten Alarm aus. **Probealarme** sind davon nicht betroffen.

So läuft House Alarm eine Weile neben bestehenden Alarm-Automationen:

1. Stell die Dauer auf 0 und schalte **Testmodus** ein.
2. Wähle für jede Art nur dein eigenes Handy und lass die Skripte leer.
3. Vergleiche die Pushes mit denen der alten Automationen; probiere
   **Probealarm** aus.
4. Passt alles, schalte die alten Automationen aus, wähle Handys, Sirene und
   Skripte und beende den Testmodus in der *Übersicht* der Einstellungsseite.

## Dashboard-Karte

House Alarm bringt eine eigene Karte mit. Im Browser lädt sie von selbst:
Dashboard bearbeiten, **Karte hinzufügen → Nach Karte → House Alarm**. Sie zeigt

- den Status, wer geschärft oder entschärft hat, und während einer Verzögerung
  die restliche Zeit,
- die offenen Türen und Fenster,
- Knöpfe zum Schärfen und Entschärfen und **Alarm aus**, solange ein Alarm läuft
  (kein Schärfen während eines Einbruchalarms),
- jeden Alarmbereich als Reiter, sobald es einen gibt. Der Alarm steht dort, wo
  er ist.

Hat ein Benutzer einen Code, fragt die Karte danach: mit einem Ziffernfeld, wenn
alle Codes aus Ziffern bestehen, sonst mit einem Textfeld. Sie zeigt nur, dass
ein Code eingegeben wurde, nie den Code oder seine Länge. Sie vergisst ihn nach
jedem Versuch, beim Verlassen der Seite und nach 30 Sekunden.

| Option | Standard | Bedeutung |
|---|---|---|
| Panel des Hauses | wird von selbst gefunden | Welcher Alarmbereich zuerst kommt |
| Titel | der Name des Geräts | |
| Alarmbereiche zeigen | an | Aus: nur der, der zuerst kommt |
| Offene Türen und Fenster zeigen | an | |

### Die Karte in der Companion App

Die App lädt die Karte nicht von selbst, sondern zeigt „Konfigurationsfehler“.
Füge sie einmal als Dashboard-Ressource hinzu:

1. **Einstellungen → Dashboards → ⋮ → Ressourcen → Ressource hinzufügen**
2. URL `/house_alarm_static/house-alarm-card.js`, Typ **JavaScript-Modul**.

Bei jedem Start hängt House Alarm die aktuelle Version der Karte an diese URL
(`?v=...`), damit die App keine alte Karte behält. Ressourcen in YAML bleiben,
wie sie sind: Ändere die Nummer dort nach einem Update selbst.

## Entitäten

Das Gerät **Alarmanlage**:

| Entität | Was sie tut |
|---|---|
| Panel (Alarmzentrale) | `disarmed`, `arming`, `armed_home`, `armed_night`, `armed_away`, `armed_vacation`, `pending`, `triggered`; schärfen (zu Hause, Nacht, abwesend, Urlaub), entschärfen, auslösen. Attribute: `changed_by`, der Benutzer, dessen Code zuletzt geschärft oder entschärft hat, bei der Tür niemand; `delay` (`exit` oder `entry`) und `delay_ends`, solange eine Verzögerung läuft; `alarms`, die Arten von Alarm in diesem Alarmbereich |
| Status | Wie das Panel, dazu `acknowledged` (nach **Alarm aus** wieder scharf) und `standby` (Tür abgeschlossen, jemand zu Hause, außerhalb des Zeitfensters) |
| Letzter Auslöser, Letzter Alarm | Raum und Name des Melders, und wann |
| Alarm, Einbruchalarm, Wasseralarm, Rauchalarm | An, solange so ein Alarm läuft (auch ein Probealarm) |
| Kohlenmonoxid-Alarm, Gasalarm, Hitzealarm | Ebenso, nur wenn so ein Melder gewählt ist |
| Offene Türen und Fenster | An, solange etwas offen ist; Attribut `sensors` |
| Sirene, wenn jemand / niemand zu Hause ist | Ob ein Einbruchalarm in diesem Modus die Sirene nutzt (Standard aus / an); gilt auch für Nacht / Urlaub |
| Testmodus | Keine Sirene, Pushes als Test markiert; schaltet sich ab, außer die Dauer ist 0 |
| Probealarm | Ein Einbruchalarm zur Probe, ohne Sirene |
| Alarm (Event) | `intrusion`, `water`, `smoke`, `carbon_monoxide`, `gas`, `heat`, `unconfirmed`, `test`, `acknowledged`, `ended` |

Jeder weitere Alarmbereich ist ein eigenes Gerät mit einem Panel, *Status*,
*Letzter Auslöser*, *Letzter Alarm*, *Einbruchalarm*, *Offene Türen und Fenster*
und den beiden Sirenen-Schaltern. *Alarm* und *Einbruchalarm* von
**Alarmanlage** sind bei einem Alarm in jedem Alarmbereich an, die übrigen
Entitäten zeigen den Hauptbereich.

Home Assistant bildet die Entitäts-IDs beim Anlegen aus den Namen in seiner
eigenen Sprache: Der Rauchalarm heißt auf Englisch
`binary_sensor.house_alarm_smoke_alarm` und auf Deutsch
`binary_sensor.alarmanlage_rauchalarm`. Diese Anleitung nennt die englischen,
auch in den Beispielen; deine stehen auf der Seite des Geräts. Sie bleiben, wenn
sich die Sprache, ein Name oder House Alarm selbst ändert.

## Aktionen

| Aktion | Felder | Was sie tut |
|---|---|---|
| `house_alarm.acknowledge` | `code` (wenn es Benutzer gibt), `panel` | Quittiert jeden laufenden Alarm, den der Code quittieren darf, oder mit dem `panel` eines Alarmbereichs nur dessen Alarme |
| `house_alarm.test_alarm` | `kind`: `intrusion_home`, `intrusion_away`, `water`, `smoke`, `carbon_monoxide`, `gas`, `heat`; `siren` (Standard aus); `panel` | Ein Probealarm (ein Einbruch im Alarmbereich von `panel`): Push als Test markiert, Hook-Skript und mit `siren` 15 s Sirene. Der Zustand der Anlage ändert sich nicht |

## Events

| Event | Daten |
|---|---|
| `house_alarm_triggered` | `incident`, `kind`, `mode`, `test`, `manual`, `repeated`, `entity_id`, `sensor`, `room`, `sensors`, `unavailable` (die aus `sensors`, die nicht mehr antworten), `people`, `started` |
| `house_alarm_acknowledged` | `incident`, `kind`, `by`, `user_id`, `device_id` |
| `house_alarm_ended` | `incident`, `kind`, `reason` (`disarmed`, `cleared`, `timeout`, `test_over`), `by` (der Benutzer, dessen Code entschärft hat), `still_active` |
| `house_alarm_open_sensors` | `open`, `unavailable` (beim Schärfen, am Ende der Ausgangsverzögerung mit dem, was seitdem aufging, und wenn durch einen Moduswechsel offene Melder zählen) |
| `house_alarm_fault` | `entity_id`, `reason` (`unavailable`, `jammed`) |
| `house_alarm_unconfirmed` | `entity_id`, `sensor`, `room`, `mode`, `reason` (`open`, `unavailable`) |
| `house_alarm_not_locked` | `entity_id` (das Schloss), `reason` (`door_open`, `jammed`, `unavailable`, `failed`, `timeout`, `unlocked_again`, `restarted`), `open` (die offenen Melder), `armed` |

Jedes Event und jedes Hook-Skript hat außerdem `partition_id` (`main` oder einen
festen Schlüssel für einen weiteren Alarmbereich) und `partition` (dessen Namen;
der Hauptbereich heißt wie das Gerät).

`mode` ist `home`, `night`, `away` oder `vacation` (nur bei Einbruchalarmen).
`repeated` ist wahr, wenn ein weiteres Gerät einen Alarm neu startet (siehe *So
entscheidet House Alarm*). `incident` und `started` sind dann die des Alarms,
`entity_id`, `sensor` und `room` die des Geräts, das jetzt meldet.
`house_alarm_fault` kennt auch den `reason` `missing`, siehe *Wenn eine Entität
gelöscht wird*.

`house_alarm_triggered` kommt bei jeder Art, **auch bei Gas**. Tritt Gas aus,
sollte nichts geschaltet werden, auch kein Licht: Ein Funke reicht. Eine
Automation, die etwas schaltet, muss Gas auslassen (siehe *Beispiele*).

### Hook-Skripte

Das Skript zur Art des Alarms startet mit den Daten von `house_alarm_triggered`
als Variablen, und noch einmal, wenn ein weiteres Gerät den Alarm neu startet
(`repeated`). Es sollte aufhören, wenn der Binärsensor des Alarms ausgeht. Nimm
für Gasalarme ein eigenes Skript, das nichts schaltet.

## Beispiele

Beide fragen das Panel, welche Alarme laufen. Trag die Entitäts-ID deines Panels
ein, falls sie anders ist (siehe *Entitäten*).

Ein Skript für Rauchalarme, das eine Durchsage wiederholt, bis der Alarm vorbei
ist:

```yaml
script:
  smoke_hook:
    mode: single
    sequence:
      - repeat:
          sequence:
            - action: tts.speak
              target:
                entity_id: tts.example
              data:
                media_player_entity_id: media_player.example
                message: "Rauch: {{ room or 'im Haus' }}! Bitte alle das Haus verlassen."
            - delay: 30
          until:
            - condition: template
              value_template: >-
                {{ 'smoke' not in (state_attr('alarm_control_panel.house_alarm', 'alarms') or []) }}
```

Licht an bei jedem echten Alarm, aber nie, wenn Gas austritt: Ein Lichtschalter
kann den Funken geben, der es entzündet. Die Bedingung lässt den Gasalarm aus
und jeden anderen Alarm, solange ein Gasalarm läuft.

```yaml
automation:
  - alias: Licht an bei einem Alarm
    triggers:
      - trigger: event
        event_type: house_alarm_triggered
        event_data:
          test: false
    conditions:
      - condition: template
        value_template: >-
          {{ trigger.event.data.kind != 'gas'
             and 'gas' not in state_attr('alarm_control_panel.house_alarm', 'alarms') }}
    actions:
      - action: light.turn_on
        target:
          entity_id: all
```

## So bleiben die Daten aktuell

House Alarm fragt nichts regelmäßig ab. Es folgt den Zustandsänderungen der
gewählten Entitäten, sobald Home Assistant gestartet ist, und weckt sich für
seine Verzögerungen selbst. Sein Zustand (scharf, laufende Alarme) übersteht
Neustarts. Was sich geändert hat, während Home Assistant aus war, wird in der
milderen Reihenfolge übernommen: Aufschließen und Heimkommen vor den Meldern,
Abschließen und Weggehen danach. Wer durch die Tür heimkommt, löst also keinen
Alarm aus, und Fenster, die beim Abschließen offen waren, bleiben wie üblich
ausgenommen.

Entitäten darfst du umbenennen: Sie sind mit ihrer Registry-ID gespeichert.
Handys sind mit ihrer Geräte-ID gespeichert. Neuere Versionen von Home Assistant
trennen Geräte, die sich mehrere Integrationen teilen. So ein Handy bekommt
dabei eine andere ID; House Alarm übernimmt sie beim nächsten Start.

### Wenn eine Entität gelöscht wird

Löschst du ein Gerät oder ziehst es in eine andere Integration um, verschwinden
seine Entitäten aus Home Assistant, und House Alarm kann ihnen nicht mehr
folgen. Ohne das Schloss schaltet Abschließen nicht mehr scharf und Aufschließen
nicht mehr unscharf.

- Eine Reparatur nennt, was fehlt, bis du es in den Einstellungen neu wählst.
- Ein Push kommt, eine Minute nach dem letzten Löschen: für Wasser, Rauch und
  die anderen Melder an die Handys ihrer Art, für Schloss, übrige Melder,
  Personen, Anwesenheitsquellen und Sirene an die für Einbruchalarme. Er kommt
  nur wieder, wenn etwas Neues fehlt, und nennt dann alles. Ein fehlendes Skript
  steht nur in der Reparatur und im Log.
- Bis dahin zählt eine fehlende Person als abwesend und ein fehlender Melder als
  einer, der nicht antwortet: Er löst keinen Alarm aus und wird beim Schärfen
  genannt.
- `house_alarm_fault` mit dem Grund `missing` und eine Warnung im Log.
- Eine neue Entität mit der alten Entitäts-ID ist nicht dieselbe: Wähle sie neu.
  Kommt dieselbe Entität zurück, folgt House Alarm ihr von selbst wieder.
- Entitäten ohne Registry-Eintrag können nach einem Start spät dran sein. Sie
  bekommen die Zeit aus *Melder ohne Antwort melden nach*.

## Hinweise zur Sicherheit

- **Alarm aus quittiert nur.** Mit einem verlorenen oder entsperrten Handy lässt
  sich die Sirene stoppen, aber nicht das Haus entschärfen. Der nächste Melder
  löst neu aus.
- Der Knopf trägt ein Token des laufenden Alarms. Alte Knöpfe tun nichts, und
  nur Handys, die für diese Art erlaubt sind, können ihn nutzen. Welches Handy es
  ist, sagt die App selbst, deshalb muss auch ihr Benutzer passen. Handys
  desselben Benutzers lassen sich nicht sicher unterscheiden.
- Wegwischen ist nicht quittieren: Der Push kommt wieder, höchstens alle 2
  Sekunden.
- Ein kurzer Code aus Ziffern bremst jemanden, der die Dateien von Home
  Assistant lesen kann, nur etwas. Gegen Raten am Panel hilft die Sperre.
- Namen von Benutzern sieht jeder, der Home Assistant öffnen kann, am Panel und
  in Events. In Logs, Reparaturen und Diagnosedaten stehen sie nicht.
- Codes per MQTT gehen im Klartext durchs Netz: Nimm einen Broker mit Passwort,
  und TLS, wenn das Tastenfeld nicht in deinem eigenen Netz hängt. Ist für MQTT
  das Debug-Protokoll an, zeigt es jede Nachricht, auch die Codes.
- House Alarm schreibt einen Code nie im Klartext ins Log oder auf die Platte.
  Home Assistant aber gibt die Daten jeder Aktion auf seinen Event-Bus und in
  seine Datenbank, bei jeder Alarmzentrale, samt dem eingegebenen Code. Damit
  Codes nicht in der Datenbank landen, schließe in den Einstellungen des
  Recorders `call_service` unter `event_types` aus. *Aktivität* zeigt dann nicht
  mehr, welche Aktion hinter einer Änderung stand.
- Die Einstellungsseite und ihre Befehle sind nur für Administratoren. Sie
  bekommen weder die Codes noch deren Hashes; ein neuer Code wird so gesendet,
  wie der Dialog es tut.
- Mit einem **Standardcode** in den Entitätseinstellungen des Panels könnte
  jeder ohne Code entschärfen. Ist einer gesetzt, meldet House Alarm eine
  Reparatur.
- **Testmodus** und die Sirenen-Schalter brauchen keinen Code, auch nicht bei
  scharfer Anlage: Jeder, der Home Assistant öffnen kann, kann sie schalten. Der
  Testmodus macht jeden Alarm leise und ohne Sirene, auch Rauch, Gas und Wasser.

## Bekannte Einschränkungen

- Empfangsbestätigungen gibt es nur auf Android; iPhones senden keine.
- Auf iPhones ist ein Alarm-Push zeitkritisch: Er kommt durch einen Fokus, aber
  nicht durch den Stummschalter, und er kommt nicht wieder, wenn du ihn
  wegwischst. Der Alarmkanal, das Bleiben auf dem Handy und das Wiederkommen gibt
  es nur auf Android. *Kritische Pushes auf iPhones* klingeln auch dann. Sie
  folgen der Dokumentation und dem Code der App; auf einem echten iPhone hat sie
  noch niemand ausprobiert. iOS ersetzt keinen kritischen Push: Ein älterer zum
  selben Alarm kann nach **Alarm aus** stehen bleiben.
- Home Assistant schreibt fehlgeschlagene Cloud-Pushes (Zeitüberschreitung,
  Mengenbegrenzung) nur ins Log. House Alarm bemerkt sie nur mit
  Empfangsbestätigung.
- Ein Schloss, das nicht meldet, wer aufgeschlossen hat, kann den Knauf innen
  nicht vom Schlüssel unterscheiden. Wer ohne Melder hereinkommt (ein Fenster
  ohne Kontakt), kann von innen aufschließen; *Aufschließen braucht jemanden zu
  Hause* verringert das.
- Der retained Zustand auf dem Broker bleibt stehen, solange Home Assistant oder
  House Alarm nicht läuft, und nach der Rückkehr zu einer Version ohne MQTT.
- Weitere Alarmbereiche sind nur für Türen, Fenster und Bewegung, und nur der
  Hauptbereich hat ein Türschloss. Ein Panel, das alle schärft, gibt es nicht.
- Nach der Rückkehr zu einer Version ohne Alarmbereiche werden **weitere
  Alarmbereiche nicht mehr überwacht, und nichts weist darauf hin**. Das Haus
  selbst läuft weiter. Mit dieser Version sind sie wieder da.
- Ältere Versionen kennen nur einen Code. Nach der Rückkehr zu einer davon
  öffnet dort der Code eines Benutzers alles: der von einem ohne Einschränkung,
  sonst der des ersten, der entschärfen darf, sonst der des ersten. Das kann
  ein eingeschränkter Benutzer sein oder, wenn alle ausgeschaltet sind, ein
  ausgeschalteter: Sonst bräuchte es dort gar keinen Code. Mit dieser Version
  ist wieder alles wie vorher.
- Nacht und Urlaub haben keine eigenen Verzögerungen, Texte oder
  Sirenen-Schalter.
- House Alarm kann einen gestörten oder gestohlenen Melder nicht von einer
  Zentrale unterscheiden, die ausfällt: Mit **Alarm, wenn sie nicht mehr
  antworten** löst ein Ausfall der Zentrale Alarm aus, wenn er länger dauert als
  die Zeit für Störungen. Ein Ausfall, der vor einem Neustart begann, ist nur
  eine Störung.
- House Alarm gibt weiter, was Melder melden. Es ersetzt nicht ihre eigene
  Sirene: Ohne Strom, Netz oder Home Assistant bleibt nur die.
- Ein Melder für Rauch und Hitze in einem Gerät löst zwei Alarme aus, wenn du
  beide wählst: Nimm nur Rauch. Rauch und Kohlenmonoxid sind absichtlich zwei
  Alarme.
- Eine Sirene. Ein House Alarm je Home Assistant.
- Pushes kommen auf allen Handys in einer Sprache, der von Home Assistant. Kennt
  House Alarm sie nicht, sind sie auf Englisch.

## Fehlerbehebung

| Problem | Prüfen |
|---|---|
| Kein Push | Das Handy ist ein Gerät der Mobile-App und für diese Art gewählt. Seine Aktion `notify.mobile_app_<name>` muss es geben. Fehlgeschlagene Aufrufe stehen im Log |
| **Alarm aus** tut nichts | Das Log sagt, warum: ein Alarm, der vorbei ist, ein Handy, das diese Art nicht quittieren darf, oder ein Event, das nicht von einem Handy kam |
| Ein Melder oder das Schloss antwortet nicht | Nach der Zeit für Störungen (ein blockiertes Schloss sofort): eine Warnung im Log, ein Push und `house_alarm_fault`; eine Info-Zeile, wenn es wieder da ist. Die Anlage arbeitet weiter |
| Push „Die Tür ist nicht abgeschlossen“ | Er sagt, warum. Bei einem Fehler des Schlosses steht dessen Meldung im Log, zum Beispiel dass es einen Code braucht (siehe *Tür abschließen (optional)*) |
| Push „Fehlt in Home Assistant“, Reparatur „fehlen Entitäten“ | Die Entität in den Einstellungen neu wählen, etwa nach dem Umzug eines Geräts in eine andere Integration (siehe *Wenn eine Entität gelöscht wird*) |
| Die Einstellungsseite lädt nicht | Schalte unter **⋮ → Neu konfigurieren** *Das Zahnrad öffnet die Einstellungsseite* aus: Das Zahnrad öffnet wieder den Dialog. Konnte die Seite nicht eingerichtet werden, sagt das Log, warum |
| Sirene bleibt still | Testmodus aus und der Sirenen-Schalter des Modus an? Einen Ton, den die Sirene ablehnt, lässt House Alarm weg (siehe Log) |
| Reparatur „erreicht kein Handy“ | Handys für Kohlenmonoxid, Gas oder Hitze wählen, oder für Rauch; bei einem Alarmbereich Handys für Einbruchalarme. Für Einbruch, Wasser und Rauch kommt sie, wenn die gewählten Handys alle weg sind, etwa ersetzt |
| „Der Code war zu oft falsch“ beim richtigen Code | Nach 3 falschen Codes ist jeder Code eine Weile gesperrt, siehe *Benutzer und Codes* |
| „Dieser Code darf das nicht“ | Der Benutzer darf es nicht oder nicht in diesem Alarmbereich |
| Reparatur „Ein Code von House Alarm bewirkt nichts“ | Die Alarmbereiche eines Benutzers wurden gelöscht: andere wählen, den Benutzer ausschalten oder löschen |
| Die Karte zeigt in der App „Konfigurationsfehler“ | Als Dashboard-Ressource hinzufügen, siehe *Die Karte in der Companion App* |
| Reparatur „House Alarm fehlt MQTT“ | MQTT ist in den Einstellungen eingeschaltet, die MQTT-Integration aber nicht eingerichtet |
| Ein Tastenfeld bekommt `no_codes` | Entschärfen per MQTT braucht einen Benutzer mit Code |
| Ein Befehl tut nichts | Nicht retained senden, und auf `<topic>/command` des richtigen Alarmbereichs; die Antwort steht auf `<topic>/command/result` |
| „Schon in einem anderen Alarmbereich“ | Ein Melder darf nur in einem Alarmbereich stehen: zuerst aus dem anderen herausnehmen oder auf der Einstellungsseite verschieben |
| Alles andere | Die Diagnosedaten herunterladen (House Alarm → ⋮ → Diagnosedaten herunterladen). Codes, Namen von Benutzern und Alarmbereichen, Texte, WLAN-Namen, Personen und Handys stehen nicht darin |

## Entfernen

**Einstellungen → Geräte & Dienste → House Alarm → ⋮ → Löschen.** Der
gespeicherte Zustand wird mitgelöscht. Deinstalliere es danach im Marketplace
(oder in HACS). Skripte und Automationen, die seine Entitäten oder Events
nutzen, musst du von Hand ändern.

## Entwicklung

```bash
pip install "pytest-homeassistant-custom-component==0.13.308" mypy==2.4.1
pytest tests --cov=custom_components.house_alarm
mypy
```

Die Zustandsmaschine (`engine.py`) und das Haus darüber (`house.py`: Schloss,
Anwesenheit, Testmodus und Sirene für alles darin) importieren nichts aus Home
Assistant und werden für sich getestet. Die Tests benutzen nur erfundene
Entitäten. Die Karte (`www/house-alarm-card.js`) braucht keinen Build-Schritt.
Ihre Tests in `tests/card` laufen in Chromium oder Chrome ohne Fenster und
werden ohne Browser übersprungen. Jede Änderung an ihr braucht eine neue
`CARD_VERSION`, ein Test prüft das. Dasselbe gilt für die Einstellungsseite:
`www/house-alarm-settings.js`, `tests/page` und `PAGE_VERSION`. Was sich einstellen
lässt und wie es geprüft wird, steht in `settings.py` und für Alarmbereiche und
Benutzer in `subentries.py`, für die Seite und den Dialog. Änderungen an dieser
Anleitung gehören in beide Sprachen, `README.md` und `README.de.md`; ein Test
vergleicht sie.

## Lizenz

MIT
