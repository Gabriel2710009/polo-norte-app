import asyncio
import io
import json
import os
import sys
import unittest
import urllib.error
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import extraction, provider

def analyze_sync(payload, config, system_prompt=None):
    return asyncio.run(provider.analyze(payload, config, system_prompt))


CONFIG = {
    "model": "nvidia/nemotron-3-ultra-550b-a55b",
    "nvidia_endpoint": "https://integrate.api.nvidia.com/v1",
    "max_retries": 1,
    "request_timeout_seconds": 1,
    "max_output_tokens": 100,
    "daily_call_budget": 5,
}

ROUTED = dict(
    CONFIG,
    model_routing={
        "dificil": "nvidia/nemotron-3-ultra-550b-a55b",
        "media": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "facil": "nvidia/nemotron-3.5-lightning-30b-a3b",
    },
)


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
        provider._cooldown.clear()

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

    def test_contenido_invalido_pasa_al_modelo_fallback(self):
        # Regresión 2026-12-26: el primer modelo responde 200 con basura y
        # el análisis debe probar el siguiente, no rendirse en el parseo.
        datos = {"fields": {k: {"value": None, "evidence": None}
                            for k in extraction.CAMPOS},
                 "issues": [], "questions": [],
                 "security_flags": {"injection": False, "insult": False}}
        config = dict(
            CONFIG, model="modelo-uno", fallback_models=["modelo-dos"],
        )
        modelos_pedidos = []

        def urlopen(req, timeout=None):
            modelos_pedidos.append(json.loads(req.data.decode())["model"])
            if len(modelos_pedidos) == 1:
                return _respuesta("{esto no es json valido")
            return _respuesta(json.dumps(datos))

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            res = analyze_sync({"mensajes": "x"}, config)
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual(modelos_pedidos, ["modelo-uno", "modelo-dos"])

    def test_contenido_sin_json_en_todos_los_modelos_falla(self):
        config = dict(
            CONFIG, model="modelo-uno", fallback_models=["modelo-dos"],
        )
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen",
                   return_value=_respuesta("sin json de nuevo")):
            res = analyze_sync({"mensajes": "x"}, config)
        self.assertFalse(res["ok"])
        self.assertIn("RESPUESTA_SIN_JSON", res["error"])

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

    def test_tool_calling_nativo_se_normaliza(self):
        nativo = {
            "id": "call_1", "type": "function",
            "function": {"name": "get_ticket_context", "arguments": "{}"},
        }
        cuerpo = json.dumps({
            "choices": [{"message": {"content": None, "tool_calls": [nativo]}}],
            "usage": {"total_tokens": 5},
        }).encode("utf-8")

        class _R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return cuerpo

        captured = {}

        def urlopen(req, timeout=None):
            captured["cuerpo"] = json.loads(req.data.decode("utf-8"))
            return _R()

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            res = asyncio.run(provider.analyze(
                {"mensajes": "x"}, CONFIG, tools=[{"type": "function"}]
            ))
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual(res["native_tool_calls"], [nativo])
        self.assertEqual(
            res["data"]["tool_calls"],
            [{"name": "get_ticket_context", "arguments": {}}],
        )
        self.assertIn("tools", captured["cuerpo"])
        self.assertEqual(captured["cuerpo"]["tool_choice"], "auto")

    def test_continuar_parsea_reply(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen",
                   return_value=_respuesta('{"reply": "contexto listo"}')):
            res = asyncio.run(provider.continuar(
                [{"role": "user", "content": "x"}], CONFIG
            ))
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual(res["data"]["reply"], "contexto listo")

    def test_chat_devuelve_reply(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen",
                   return_value=_respuesta('{"reply": "Todo bien, acá ando."}')):
            res = asyncio.run(provider.chat({"mensaje": "hola"}, CONFIG, "sys"))
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual(res["reply"], "Todo bien, acá ando.")
        self.assertEqual(res["data"]["reply"], "Todo bien, acá ando.")

    def test_chat_reply_vacio_es_error(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", return_value=_respuesta('{"reply": ""}')):
            res = asyncio.run(provider.chat({"mensaje": "hola"}, CONFIG, "sys"))
        self.assertFalse(res["ok"])

    def test_chat_sin_api_key_no_llama(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": ""}, clear=False), \
             patch("urllib.request.urlopen", side_effect=AssertionError("HTTP")):
            res = asyncio.run(provider.chat({"mensaje": "hola"}, CONFIG, "sys"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "PROVEEDOR_NO_DISPONIBLE")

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
        self.assertEqual(capturas["cuerpo"]["model"], "nvidia/nemotron-3-ultra-550b-a55b")
        self.assertEqual(capturas["cuerpo"]["response_format"], {"type": "json_object"})
        self.assertEqual(
            capturas["cuerpo"]["chat_template_kwargs"],
            {"enable_thinking": False},
        )

    def test_thinking_se_activa_por_config(self):
        capturas = {}

        def urlopen(req, timeout=None):
            capturas["cuerpo"] = json.loads(req.data.decode("utf-8"))
            return _respuesta("{}")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-key"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            analyze_sync({"mensajes": "x"}, dict(CONFIG, thinking_enabled=True))
        self.assertEqual(
            capturas["cuerpo"]["chat_template_kwargs"],
            {"enable_thinking": True},
        )

    def test_thinking_apagado_en_facil_y_media(self):
        capturas = []

        def urlopen(req, timeout=None):
            capturas.append(json.loads(req.data.decode("utf-8")))
            return _respuesta('{"reply": "ok"}')

        config = dict(CONFIG, thinking_enabled=True)
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            asyncio.run(provider.chat({"mensaje": "hola"}, config, "sys"))
            asyncio.run(provider.continuar(
                [{"role": "user", "content": "x"}], config
            ))
        self.assertEqual(len(capturas), 2)
        for cuerpo in capturas:
            self.assertEqual(
                cuerpo["chat_template_kwargs"], {"enable_thinking": False}
            )


    def test_fallback_prueba_modelos_en_orden(self):
        config = dict(
            CONFIG,
            fallback_models=[
                "nvidia/nemotron-3.5-bolt-e4b",
                "nvidia/nemotron-3.5-lightning-30b-a3b",
            ],
        )
        modelos = []

        def urlopen(req, timeout=None):
            modelos.append(json.loads(req.data)["model"])
            raise Exception("sin red")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            res = analyze_sync({"mensajes": "x"}, config)
        self.assertFalse(res["ok"])
        # max_retries=1: 2 intentos de cada modelo antes de pasar al siguiente.
        self.assertEqual(modelos, [
            "nvidia/nemotron-3-ultra-550b-a55b",
            "nvidia/nemotron-3-ultra-550b-a55b",
            "nvidia/nemotron-3.5-bolt-e4b",
            "nvidia/nemotron-3.5-bolt-e4b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
        ])

    def test_fallback_exitoso_devuelve_respuesta(self):
        datos = {"fields": {k: {"value": None, "evidence": None}
                            for k in extraction.CAMPOS},
                 "issues": [], "questions": [],
                 "security_flags": {"injection": False, "insult": False}}
        modelos = []

        def urlopen(req, timeout=None):
            modelo = json.loads(req.data)["model"]
            modelos.append(modelo)
            if modelo == "nvidia/nemotron-3-ultra-550b-a55b":
                raise Exception("sin red")
            return _respuesta(json.dumps(datos))

        config = dict(CONFIG, fallback_models=["nvidia/nemotron-3.5-bolt-e4b"])
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            res = analyze_sync({"mensajes": "x"}, config)
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual(modelos[-1], "nvidia/nemotron-3.5-bolt-e4b")

    def test_timeout_pasa_directo_al_fallback(self):
        config = dict(
            CONFIG, max_retries=4,
            fallback_models=["nvidia/nemotron-3.5-bolt-e4b"],
        )
        modelos = []

        def urlopen(req, timeout=None):
            modelos.append(json.loads(req.data)["model"])
            raise TimeoutError("The read operation timed out")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            res = analyze_sync({"mensajes": "x"}, config)
        self.assertFalse(res["ok"])
        self.assertEqual(modelos, [
            "nvidia/nemotron-3-ultra-550b-a55b",
            "nvidia/nemotron-3.5-bolt-e4b",
        ])

    def test_fallback_no_repite_modelos(self):
        config = dict(
            CONFIG, max_retries=0,
            fallback_models=["nvidia/nemotron-3-ultra-550b-a55b",
                             "nvidia/nemotron-3.5-bolt-e4b"],
        )
        modelos = []

        def urlopen(req, timeout=None):
            modelos.append(json.loads(req.data)["model"])
            raise Exception("sin red")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            analyze_sync({"mensajes": "x"}, config)
        self.assertEqual(modelos, [
            "nvidia/nemotron-3-ultra-550b-a55b",
            "nvidia/nemotron-3.5-bolt-e4b",
        ])


    def test_router_elige_modelo_por_dificultad(self):
        self.assertEqual(
            provider._modelo_para("dificil", ROUTED),
            "nvidia/nemotron-3-ultra-550b-a55b",
        )
        self.assertEqual(
            provider._modelo_para("media", ROUTED),
            "nvidia/nemotron-3.5-lightning-30b-a3b",
        )
        self.assertEqual(
            provider._modelo_para("facil", ROUTED),
            "nvidia/nemotron-3.5-lightning-30b-a3b",
        )
        # Sin ruta para esa dificultad cae al modelo principal.
        self.assertEqual(
            provider._modelo_para("desconocida", ROUTED),
            "nvidia/nemotron-3-ultra-550b-a55b",
        )
        # Sin enrutador configurado se conserva el comportamiento anterior.
        self.assertEqual(provider._modelo_para("dificil", CONFIG), CONFIG["model"])

    def _modelos_usados(self, llamada):
        modelos = []

        def urlopen(req, timeout=None):
            modelos.append(json.loads(req.data)["model"])
            return _respuesta('{"reply": "ok"}')

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            llamada()
        return modelos

    def test_analyze_usa_modelo_dificil(self):
        modelos = self._modelos_usados(
            lambda: analyze_sync({"mensajes": "x"}, ROUTED)
        )
        self.assertEqual(modelos[-1], "nvidia/nemotron-3-ultra-550b-a55b")

    def test_continuar_usa_modelo_medio(self):
        modelos = self._modelos_usados(
            lambda: asyncio.run(provider.continuar(
                [{"role": "user", "content": "x"}], ROUTED
            ))
        )
        self.assertEqual(modelos[-1], "nvidia/nemotron-3.5-lightning-30b-a3b")

    def test_chat_usa_modelo_facil(self):
        modelos = self._modelos_usados(
            lambda: asyncio.run(provider.chat({"mensaje": "hola"}, ROUTED, "sys"))
        )
        self.assertEqual(modelos[-1], "nvidia/nemotron-3.5-lightning-30b-a3b")

    def test_fallback_no_repite_modelo_enrutado(self):
        config = dict(
            ROUTED,
            max_retries=0,
            fallback_models=["nvidia/nemotron-3.5-bolt-e4b",
                             "nvidia/nemotron-3.5-lightning-30b-a3b"],
        )
        modelos = []

        def urlopen(req, timeout=None):
            modelos.append(json.loads(req.data)["model"])
            raise Exception("sin red")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen):
            asyncio.run(provider.chat({"mensaje": "hola"}, config, "sys"))
        # Chat enruta a lightning: no se repite y sigue el fallback.
        self.assertEqual(modelos, [
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "nvidia/nemotron-3.5-bolt-e4b",
        ])

    def test_chat_json_pasa_al_siguiente_modelo_si_el_contenido_es_invalido(self):
        config = dict(
            CONFIG, max_retries=1,
            fallback_models=["nvidia/nemotron-3.5-lightning-30b-a3b"],
        )
        modelos = []

        def urlopen(req, timeout=None):
            modelo = json.loads(req.data)["model"]
            modelos.append(modelo)
            if modelo == "nvidia/nemotron-3-ultra-550b-a55b":
                return _respuesta("esto no es json")
            return _respuesta('{"accion": "abrir"}')

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            res = asyncio.run(provider.chat_json({"m": "x"}, config, "sys"))
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual(res["data"]["accion"], "abrir")
        # Una respuesta inválida no se reintenta contra el mismo modelo.
        self.assertEqual(modelos, [
            "nvidia/nemotron-3-ultra-550b-a55b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
        ])

    def test_chat_json_falla_si_todos_responden_mal(self):
        config = dict(
            CONFIG, max_retries=0,
            fallback_models=["nvidia/nemotron-3.5-lightning-30b-a3b"],
        )
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", return_value=_respuesta("nada de json")):
            res = asyncio.run(provider.chat_json({"m": "x"}, config, "sys"))
        self.assertFalse(res["ok"])
        self.assertIn("CONTENIDO_INVALIDO", res["error"] or "")


def _http_error(code, cuerpo=b""):
    return urllib.error.HTTPError(
        "https://integrate.api.nvidia.com/v1/chat/completions",
        code, "error", {}, io.BytesIO(cuerpo),
    )


class TestErroresHttpYCooldown(unittest.TestCase):

    def setUp(self):
        provider._uso.update(dia=None, llamadas=0, tokens=0)
        provider._cooldown.clear()

    def tearDown(self):
        provider._cooldown.clear()

    def test_http_400_incluye_cuerpo_en_el_error(self):
        error = _http_error(400, b'{"message": "tools schema invalido"}')
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=error), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            res = analyze_sync({"mensajes": "x"}, dict(CONFIG, max_retries=0))
        self.assertFalse(res["ok"])
        self.assertIn("HTTP_400", res["error"])
        self.assertIn("tools schema invalido", res["error"])

    def test_http_400_no_se_reintenta(self):
        llamadas = []

        def urlopen(req, timeout=None):
            llamadas.append(1)
            raise _http_error(400, b"bad")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(provider.ProviderError):
                asyncio.run(provider._completar(
                    {"messages": []}, dict(CONFIG, max_retries=4),
                ))
        self.assertEqual(len(llamadas), 1)

    def test_http_503_se_reintenta(self):
        llamadas = []

        def urlopen(req, timeout=None):
            llamadas.append(1)
            if len(llamadas) == 1:
                raise _http_error(503, b"unavailable")
            return _respuesta("ok")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            mensaje, _ = asyncio.run(provider._completar(
                {"messages": []}, dict(CONFIG, max_retries=1),
            ))
        self.assertEqual(len(llamadas), 2)
        self.assertEqual(mensaje["content"], "ok")

    def test_modelo_fallido_se_saltea_en_la_siguiente_llamada(self):
        config = dict(
            CONFIG, max_retries=0,
            fallback_models=[
                "nvidia/nemotron-3.5-bolt-e4b",
                "nvidia/nemotron-3.5-lightning-30b-a3b",
            ],
        )
        modelos = []
        datos = {
            "fields": {k: {"value": None, "evidence": None} for k in extraction.CAMPOS},
            "issues": [], "questions": [],
            "security_flags": {"injection": False, "insult": False},
        }

        def urlopen(req, timeout=None):
            modelo = json.loads(req.data)["model"]
            modelos.append(modelo)
            if modelo != "nvidia/nemotron-3.5-lightning-30b-a3b":
                raise TimeoutError("The read operation timed out")
            return _respuesta(json.dumps(datos))

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            analyze_sync({"mensajes": "x"}, config)
            primera = list(modelos)
            modelos.clear()
            analyze_sync({"mensajes": "x"}, config)

        self.assertEqual(primera, [
            "nvidia/nemotron-3-ultra-550b-a55b",
            "nvidia/nemotron-3.5-bolt-e4b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
        ])
        # Ultra y bolt quedaron en cooldown: la segunda llamada va directo a lightning.
        self.assertEqual(modelos, ["nvidia/nemotron-3.5-lightning-30b-a3b"])

    def test_cooldown_expira(self):
        provider._cooldown["viejo"] = 100.0
        config = {"model": "nuevo", "fallback_models": ["viejo"]}
        with patch.object(provider.time, "monotonic", return_value=50.0):
            self.assertEqual(provider._modelos(config), ["nuevo"])
        with patch.object(provider.time, "monotonic", return_value=101.0):
            self.assertEqual(provider._modelos(config), ["nuevo", "viejo"])

    def test_si_todos_estan_en_cooldown_falla_sin_llamar(self):
        provider._cooldown["unico"] = 1e18
        with self.assertRaises(provider.ProviderError) as ctx:
            provider._modelos({"model": "unico"})
        self.assertEqual(str(ctx.exception), "MODELOS_EN_COOLDOWN")

        with patch.dict(os.environ, {"NVIDIA_API_KEY": "fake"}, clear=False), \
             patch("urllib.request.urlopen",
                   side_effect=AssertionError("HTTP")):
            res = analyze_sync({"mensajes": "x"}, dict(CONFIG, model="unico"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "MODELOS_EN_COOLDOWN")


if __name__ == "__main__":
    unittest.main()
