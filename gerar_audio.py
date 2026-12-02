"""
Robô de áudio do Taquiprati.

1. Pergunta ao site quais crônicas precisam de áudio.
2. Gera o MP3 com as vozes neurais do Microsoft Edge (edge-tts, grátis).
   Se o serviço do Edge falhar, tenta a voz livre Piper (qualidade menor).
3. Envia o MP3 de volta para o site.
"""
import asyncio
import os
import subprocess
import sys
import tempfile
import time
import wave

import requests
from mutagen.mp3 import MP3

SITE = os.environ.get("TQP_SITE", "").rstrip("/")
TOKEN = os.environ.get("TQP_TOKEN", "")
HDR = {"X-TQP-Token": TOKEN, "User-Agent": "TaquipratiAudioBot/1.0 (+github actions)"}
LIMITE = int(os.environ.get("TQP_LIMITE", "5"))


def pendentes():
    r = requests.get(
        f"{SITE}/wp-json/tqp/v1/audio-pendentes",
        headers=HDR,
        params={"limite": LIMITE, "token": TOKEN, "_": int(time.time())},
        timeout=90,
    )
    if r.status_code in (401, 403):
        sys.exit(
            f"O site recusou o robô (HTTP {r.status_code}). Confira: robô ligado em "
            "Configurações › Áudio das crônicas, TQP_TOKEN igual ao do site, e se o Cloudflare "
            "não está bloqueando (Security › Bots)."
        )
    r.raise_for_status()
    try:
        return r.json()
    except ValueError:
        sys.exit("O site não respondeu em JSON. Primeiros caracteres: " + r.text[:300])


async def _edge(texto, voz, vel, destino):
    import edge_tts

    await edge_tts.Communicate(texto, voz, rate=vel).save(destino)


def gerar_edge(texto, voz, vel, destino):
    erro = None
    for tentativa in range(3):
        try:
            asyncio.run(_edge(texto, voz, vel, destino))
            if os.path.getsize(destino) > 10_000:
                return
            erro = RuntimeError("arquivo vazio")
        except Exception as e:  # noqa: BLE001
            erro = e
        time.sleep(10 * (tentativa + 1))
    raise RuntimeError(f"Edge falhou: {erro}")


def gerar_piper(texto, destino):
    """Plano B: voz livre Piper (pt_BR faber), roda no próprio GitHub."""
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "piper-tts"], check=True)
    from piper import PiperVoice  # type: ignore

    base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx"
    modelo = os.path.join(tempfile.gettempdir(), "pt_BR-faber-medium.onnx")
    for ext in ("", ".json"):
        if not os.path.exists(modelo + ext):
            with open(modelo + ext, "wb") as f:
                f.write(requests.get(base + ext, timeout=300).content)
    voice = PiperVoice.load(modelo)
    wav = destino[:-4] + ".wav"
    with wave.open(wav, "wb") as wf:
        voice.synthesize_wav(texto, wf)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-ac", "1", "-b:a", "64k", destino], check=True)


def enviar(item, arquivo, voz):
    seg = int(MP3(arquivo).info.length)
    with open(arquivo, "rb") as f:
        r = requests.post(
            f"{SITE}/wp-json/tqp/v1/audio",
            headers=HDR,
            data={"id": item["id"], "hash": item["hash"], "seg": seg, "voz": voz, "token": TOKEN},
            files={"arquivo": (f"cronica-{item['id']}.mp3", f, "audio/mpeg")},
            timeout=300,
        )
    if r.status_code == 409:
        print(f"   ↻ o texto mudou durante a gravação; será refeito na próxima rodada")
        return True
    if r.status_code >= 300:
        print(f"   ✗ o site recusou o envio (HTTP {r.status_code}): {r.text[:300]}")
        return False
    print(f"   ✓ enviado ({seg // 60} min {seg % 60} s)")
    return True


def main():
    if not SITE or not TOKEN:
        sys.exit("Faltam os segredos TQP_SITE e TQP_TOKEN no GitHub (Settings › Secrets › Actions).")
    itens = pendentes()
    if not itens:
        print("Nenhuma crônica esperando áudio. Até a próxima hora!")
        return
    falhas = 0
    for item in itens:
        print(f"• {item['titulo']} (ID {item['id']}, voz {item['voz']})")
        with tempfile.TemporaryDirectory() as d:
            mp3 = os.path.join(d, "audio.mp3")
            voz = item["voz"]
            try:
                gerar_edge(item["texto"], item["voz"], item.get("velocidade", "-5%"), mp3)
            except Exception as e:  # noqa: BLE001
                print(f"   ! {e} — tentando a voz Piper")
                try:
                    gerar_piper(item["texto"], mp3)
                    voz = "piper:pt_BR-faber-medium"
                except Exception as e2:  # noqa: BLE001
                    print(f"   ✗ Piper também falhou: {e2}")
                    falhas += 1
                    continue
            if not enviar(item, mp3, voz):
                falhas += 1
    if falhas:
        sys.exit(f"{falhas} crônica(s) com problema — veja as mensagens acima.")


if __name__ == "__main__":
    main()
