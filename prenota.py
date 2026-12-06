import os, re, sys, json, time, fcntl, argparse, requests
from datetime import datetime, date
from zoneinfo import ZoneInfo

BASE = "https://app.shaggyowl.com/funzioniapp/v407"
TZ = ZoneInfo("Europe/Rome")
GIORNI = {"lun": 0, "mar": 1, "mer": 2, "gio": 3, "ven": 4, "sab": 5, "dom": 6}


def login(s):
    r = s.post(f"{BASE}/loginApp", data={
        "versione": "71", "tipo": "web",
        "pass": os.environ["PALESTRA_PASS"],
        "mail": os.environ["PALESTRA_MAIL"],
        "langauge": "it"}, timeout=20)
    r.raise_for_status()
    j = r.json()
    if "sessione" not in j.get("parametri", {}):
        sys.exit(f"Login fallito: {j.get('messaggio')}")
    p = j["parametri"]
    return p["sessione"]["codice_sessione"], p["sedi_collegate"][0]["id_sede"]


def palinsesto(s, sess, sede, giorno):
    r = s.post(f"{BASE}/palinsesti", data={
        "id_sede": sede, "codice_sessione": sess, "giorno": giorno}, timeout=20)
    r.raise_for_status()
    return r.json()["parametri"]["lista_risultati"][0]["giorni"]


def prenota(s, sess, sede, id_orario, data_iso):
    r = s.post(f"{BASE}/prenotazione_new", data={
        "id_sede": sede, "codice_sessione": sess,
        "id_orario_palinsesto": id_orario, "data": data_iso,
        "supporta_scelta_abbonamento": "1"}, timeout=20)
    return r.json()


def prenotata(o):
    p = o["prenotazioni"]
    return p.get("utente_prenotato") not in ("0", "", None) or "prenotati" in p["frase"].lower()


def stato(o):
    p = o["prenotazioni"]
    m = re.search(r"apriranno il (\d\d-\d\d-\d{4}) alle (\d\d:\d\d)", p["frase"])
    if m:
        dt = datetime.strptime(f"{m.group(1)} {m.group(2)}", "%d-%m-%Y %H:%M")
        return "apre", dt.replace(tzinfo=TZ)
    if p.get("id_disponibilita") == "1":
        return ("aperta" if int(p["numero_posti_disponibili"]) > 0 else "piena"), None
    return "chiusa", None


def tenta(s, sess, sede, o, d, nome):
    for _ in range(40):  # circa 30 secondi di tentativi
        try:
            j = prenota(s, sess, sede, o["id_orario_palinsesto"], d.isoformat())
        except Exception as e:
            print(f"  errore di rete: {e}")
            time.sleep(1)
            continue
        if j.get("status") == 2:
            print(f"[PRENOTATA] {nome}")
            return True
        print(f"  tentativo fallito: {j.get('messaggio')}")
        time.sleep(0.75)
    print(f"[NON riuscita] {nome}")
    return False


def prova_giorno(s, sess, sede, d, cands, wait, dry):
    for o in cands:
        nome = f"{d} {o['orario_inizio']} {o['nome_corso'].strip()}"
        inizio = datetime.combine(d, datetime.strptime(o["orario_inizio"], "%H:%M").time(), TZ)
        if inizio <= datetime.now(TZ):
            continue
        st, apre = stato(o)
        if st == "apre":
            attesa = (apre - datetime.now(TZ)).total_seconds()
            if attesa > wait * 60:
                # non scendo alle opzioni meno preferite: aspetto il prossimo giro
                print(f"[apre {apre:%d/%m %H:%M}, ci penso più tardi] {nome}")
                return sess, sede
            print(f"[attendo apertura {apre:%H:%M:%S}] {nome}")
            if dry:
                return sess, sede
            time.sleep(max(0, attesa))
            sess, sede = login(s)
        elif st == "piena":
            print(f"[piena, provo la successiva] {nome}")
            continue
        elif st == "chiusa":
            print(f"[chiusa, provo la successiva] {nome}")
            continue
        elif dry:
            print(f"[prenoterebbe subito] {nome}")
            return sess, sede
        if tenta(s, sess, sede, o, d, nome):
            return sess, sede
    return sess, sede


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="orari.json")
    ap.add_argument("--wait", type=int, default=16, help="minuti massimi di attesa per l'apertura")
    ap.add_argument("--dry-run", action="store_true", help="mostra cosa farebbe, senza prenotare")
    a = ap.parse_args()

    lock = open("/tmp/palestra.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Un'altra esecuzione è già in corso, esco.")
        return

    voluti = json.load(open(a.config))
    s = requests.Session()
    sess, sede = login(s)
    now = datetime.now(TZ)

    for g in palinsesto(s, sess, sede, now.date().isoformat()):
        d = date.fromisoformat(g["giorno"])
        for v in voluti:
            if GIORNI[v["giorno"].lower()[:3]] != d.weekday():
                continue
            lezioni = [o for o in g["orari_giorno"] if v["corso"].lower() in o["nome_corso"].lower()]
            if any(prenotata(o) for o in lezioni):
                print(f"[già prenotato] {d} {v['corso']}")
                continue
            cands = [o for ora in v["ore"] for o in lezioni if o["orario_inizio"] == ora]
            if not cands:
                print(f"[nessuna lezione negli orari scelti] {d} {v['corso']}")
                continue
            sess, sede = prova_giorno(s, sess, sede, d, cands, a.wait, a.dry_run)


if __name__ == "__main__":
    main()
