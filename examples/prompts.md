# Prompt cookbook — FLUX.1-dev Q6_K

FLUX.1-dev responds to plain, dense natural language. No `masterpiece, best quality` spam: those tokens
are CLIP-era habits and mostly waste the T5 budget. Put the subject first, then material, light, lens.

## Base recipe

```text
<subject with one or two concrete attributes>, <material / surface>, <light direction and quality>,
<lens and framing>, <mood>
```

Keep it under ~60 words. Beyond that, extra clauses compete instead of stacking.

## Ten starting points

| Intent | Prompt |
| --- | --- |
| Product macro | `a matte titanium watch crown on black slate, fine machining marks, hard raking light from the left, 100mm macro, shallow depth of field` |
| Portrait | `a 40-year-old fisherman, weathered skin, salt-crusted wool sweater, overcast north light, 85mm, chest-up, muted palette` |
| Architecture | `a brutalist concrete stairwell, wet floor reflection, single fluorescent tube overhead, 24mm, symmetrical, cold cyan cast` |
| Environment | `a flooded rice terrace at blue hour, mirror water, low fog between ridges, 35mm, wide, deep focus` |
| Texture study | `rust blooming through enamel paint on a steel door, orange flakes, diffuse daylight, 50mm, tight crop` |
| Food | `a torn sourdough loaf, steam, flour dust in a light beam, dark wood table, 60mm, three-quarter view` |
| Sci-fi prop | `a scuffed orange EVA helmet visor reflecting a docking bay, condensation, practical LED spill, 85mm` |
| Vehicle | `a dusty rally car fender caked in mud, gravel spray frozen mid-air, low sun behind, 200mm, compressed` |
| Text in image | `a hand-painted enamel sign reading "OPEN 24 HOURS" on a brick wall, chipped edges, overcast light, straight-on` |
| Character sheet | `turnaround sheet of a courier in a canvas coat, front and side view, flat grey studio background, even light` |

## Negative prompt

FLUX.1-dev is guidance-distilled; at CFG 1.0 the negative prompt is inert. The gateway still accepts
`--neg` and applies it only when you raise `--cfg` above ~1.5, at the cost of contrast:

```text
blurry, low contrast, extra fingers, watermark, text artifacts
```

## Size and steps

| Size | Steps | Time (RTX 5070 Ti Laptop 12 GB) | Use |
| --- | --- | --- | --- |
| 768×768 | 12 | ~52 s | prompt exploration |
| 1024×1024 | 20 | **90 s** | default deliverable |
| 1024×1024 | 28 | ~118 s | final, slightly more micro-detail |
| 1216×832 | 20 | ~95 s | landscape |

FLUX was trained around 1 MP. Going to 1536 px mostly adds invented detail and VRAM pressure; upscale
afterwards instead.

## CLI recipes

```powershell
# one shot, save the returned URL
curl.exe -s http://127.0.0.1:18210/v1/chat/completions `
  -H "Authorization: Bearer $(Get-Content .\api-key.txt -Raw)" `
  -H 'Content-Type: application/json' `
  -d '{"model":"flux-dev-q6k","messages":[{"role":"user","content":"a matte titanium watch crown on black slate, hard raking light, 100mm macro --size 1024x1024 --steps 28 --seed 777"}]}'
```

```python
# a seed sweep: same composition, four light directions
import requests

key = open("api-key.txt").read().strip()
lights = [
    "hard raking light from the left",
    "soft overcast light",
    "single warm practical from behind",
    "cold rim light from the right",
]
for light in lights:
    r = requests.post(
        "http://127.0.0.1:18210/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": "flux-dev-q6k",
            "messages": [{
                "role": "user",
                "content": f"a matte titanium watch crown on black slate, {light}, 100mm macro --seed 777",
            }],
        },
        timeout=600,
    ).json()
    print(light, "->", r["choices"][0]["message"]["content"])
```

## Reproducibility

Same seed + size + steps + sampler + scheduler + torch build ⇒ byte-identical PNG on this machine
(verified: [`docs/VERIFICATION.md`](../docs/VERIFICATION.md)). Changing the driver, the CUDA build or the
GPU changes the numbers; re-run `.\verify.bat -MakeBaseline` and treat later renders as a new baseline.
