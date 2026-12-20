"""Verknüpfungen zwischen den Beständen (Vorschlag kg_verknuepfung, Schritte 1–4).

Nichts hier schreibt in den Bestandsgraphen. Die Module erzeugen **Kandidaten** mit Stufe und Belegen
und messen sie: an den vorhandenen ``owl:sameAs``-Brücken (Recall) und an gelesenen Stichproben
(Präzision). Was davon live geht, entscheidet ein späterer Schritt (Ebene ``links``).

* ``namen``     — Namen falten und vergleichen (historische Schreibungen)
* ``wortlaut``  — Schritt 1: Nennungen in Stücken, die in zwei Editionen mit gleichem Wortlaut stehen
* ``fenster``   — Schritt 2: Wirkungsfenster je Person aus datierten Erwähnungen (QLever)
* ``karten``    — Schritt 3: Personenkarten, Kandidaten über Embeddings und Namensschlüssel, Recall
* ``bewerten``  — Schritt 4: Merkmale, Stufen, LLM-Richter für die Zwischenzone
"""
