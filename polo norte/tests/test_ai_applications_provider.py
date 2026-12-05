import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import extraction, provider

def analyze_sync(payload, config, system_prompt=None):
    return asyncio.run(provider.analyze(payload, config, system_prompt))


CONFIG = {
    "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia_endpoint": "https://integrate.api.nvidia.com/v1",
    "max_retries": 1,
    "request_timeout_seconds": 1,
    "max_output_tokens": 100,
    "daily_call_budget": 5,
}


class _FakeResponse:
    def __init__(self, cuerpo):
        self.cuerpo = cuerpo

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.cuerpo


def _respuesta(contenido):
    cuerpo = json.dumps({
        "choices": [{"message": {"content": contenido}}],
        "usage": {"total_tokens": 10},
    }).encode("utf-8")
    return _FakeResponse(cuerpo)


class TestProveedor(unittest.TestCase):

    def setUp(self):
        provider._uso.update(dia=None, llamadas=0, tokens=0)

    def test_sin_api_key_no_hace_llamada(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": ""}, clear=False), \
             patch("urllib.request.urlopen", side_effect=AssertionError("HTTP")):
            res = analyze_sync({"mensajes": "x"}, CONFIG)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "PROVEEDOR_NO_DISPONIBLE")

    def test_respuesta_valida(self):
        datos = {"fields": {k: {"value": None, "evidence": None}
                            for k in extraction.CAMPOS},
                 "issues": [], "questions": [],
                 "security_flags": {"injection": False, "insult": False}}
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", return_value=_respuesta(json.dumps(datos))):
            res = analyze_sync({"mensajes": "x"}, CONFIG)
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual(res["data"], datos)

    def test_contenido_como_lista_se_normaliza(self):
        datos = {"fields": {k: {"value": None, "evidence": None}
                            for k in extraction.CAMPOS},
                 "issues": [], "questions": [],
                 "security_flags": {"injection": False, "insult": False}}
        cuerpo = json.dumps({
            "choices": [{"message": {"content": [{"text": json.dumps(datos)}]}}],
            "usage": {"total_tokens": 1},
        }).encode("utf-8")

        class _R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return cuerpo

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", return_value=_R()):
            res = analyze_sync({"mensajes": "x"}, CONFIG)
        self.assertTrue(res["ok"], res["error"])

    def test_schema_invalido_no_se_acepta(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", return_value=_respuesta('{"fields": []}')):
            res = analyze_sync({"mensajes": "x"}, CONFIG)
        self.assertFalse(res["ok"])
        self.assertIn("SCHEMA_INVALIDO", res["error"])

    def test_error_de_red_devuelve_fallback(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=Exception("sin red")), \
             patch("time.sleep"):
            res = analyze_sync({"mensajes": "x"}, CONFIG)
        self.assertFalse(res["ok"])
        self.assertIsNone(res["data"])

    def test_reintentos_configurables_antes_de_fallback(self):
        config = dict(CONFIG, max_retries=4)
        llamadas = []

        def urlopen(req, timeout=None):
            llamadas.append(1)
            raise Exception("sin red")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            res = analyze_sync({"mensajes": "x"}, config)
        self.assertFalse(res["ok"])
        self.assertEqual(len(llamadas), 5)

    def test_presupuesto_agotado(self):
        from datetime import date
        provider._uso.update(dia=date.today().isoformat(), llamadas=5, tokens=0)
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=AssertionError("HTTP")):
            res = analyze_sync({"mensajes": "x"}, CONFIG)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "PRESUPUESTO_DIARIO_AGOTADO")

    def test_url_y_modelo_correctos(self):
        capturas = {}

        def urlopen(req, timeout=None):
            capturas["url"] = req.full_url
            capturas["cuerpo"] = json.loads(req.data.decode("utf-8"))
            return _respuesta("{}")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            analyze_sync({"mensajes": "x"}, CONFIG)
        self.assertEqual(
            capturas["url"],
            "https://integrate.api.nvidia.com/v1/chat/completions",
        )
        self.assertEqual(capturas["cuerpo"]["model"], "nvidia/nemotron-3.5-lightning-30b-a3b")
        self.assertEqual(capturas["cuerpo"]["response_format"], {"type": "json_object"})


if __name__ == "__main__":
    unittest.main()
