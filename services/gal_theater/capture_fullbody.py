"""Capture a front-facing full-body reference image (white background) of a Live2D model into assets/cast/<id>/fullbody.png.

Usage: python capture_fullbody.py <character_id> [model_path]
  No model path: use the theater's Yui (yui-sister).
  With a model path (the live2d path from the main app's character card, e.g. /workshop/<id>/Blue cat/Blue cat.model3.json):
  swap to that model in the theater page before capturing -- model files are fetched from the main app on 48911 (the 3200 bridge does not serve the workshop directory).
Requires the 3200 service to be running. The capture is auto-cropped and centered on a 3:4 white canvas."""
import os
import sys
from playwright.sync_api import sync_playwright

cid = sys.argv[1] if len(sys.argv) > 1 else 'yui'
model = sys.argv[2] if len(sys.argv) > 2 else None
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gal_paths  # M45
OUT = os.path.join(gal_paths.CAST_IMG, cid, 'fullbody.png')

POSE = """() => {
  document.querySelectorAll('body > *').forEach(n => { if (n.id !== 'live2d-container') n.style.visibility = 'hidden'; });
  document.body.style.background = '#ffffff';
  const c = document.getElementById('live2d-container'); if (c) { c.style.opacity = '1'; c.style.visibility = 'visible'; }
  live2dManager.setTemporaryPoseOverride('zz_ref', cm => {
    ['ParamAngleX','ParamAngleY','ParamAngleZ','ParamBodyAngleX','ParamBodyAngleY','ParamBodyAngleZ','ParamEyeBallX','ParamEyeBallY']
      .forEach(id => { try { cm.setParameterValueById(id, 0); } catch (e) {} });
    ['ParamEyeLOpen','ParamEyeROpen'].forEach(id => { try { cm.setParameterValueById(id, 1); } catch (e) {} });
    ['ParamEyeLSmile','ParamEyeRSmile'].forEach(id => { try { cm.setParameterValueById(id, 0); } catch (e) {} });
  }, {priority: 99});
}"""
FIT = """() => { const m = live2dManager.currentModel, s = live2dManager.pixi_app.stage;
  const W = innerWidth, H = innerHeight; const b = m.getBounds();
  const k = Math.min(W * 0.9 / b.width, H * 0.95 / b.height);
  s.scale.set(s.scale.x * k, s.scale.y * k);
  const b2 = m.getBounds(); s.position.set(s.position.x + (W / 2 - (b2.x + b2.width / 2)), s.position.y + (H * 0.025 - b2.y));
  s.alpha = 1; s.visible = true;
  return [b2.x|0, b2.y|0, b2.width|0, b2.height|0]; }"""

with sync_playwright() as p:
    b = p.chromium.launch(headless=True, executable_path="C:/Program Files/Google/Chrome/Application/chrome.exe",
                          args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
    pg = b.new_page(viewport={"width": 900, "height": 1400})
    pg.goto("http://127.0.0.1:3200/index.html?presets=1", wait_until="domcontentloaded")
    pg.wait_for_function("!!(window.live2dManager && window.live2dManager.currentModel && window.DemoVNMotion) && !window.live2dManager._isLoadingModel", timeout=90000)
    pg.wait_for_timeout(1500)
    if model:
        # 换成该角色自己的模型（主程序直接托管 /workshop 与 /static/live2d 下的模型）
        url = model if model.startswith('/') else '/' + model   # 走 3200 同源转发（桥把 /workshop、/user_live2d 转给主程序）
        url = url.replace(' ', '%20')
        print('load', url)
        # 页面自己的 Yui 可能还在加载（_isLoadingModel），等它完再换，否则 loadModel 直接拒绝
        pg.wait_for_function("!window.live2dManager._isLoadingModel", timeout=90000)
        pg.wait_for_timeout(500)
        pg.evaluate("""async (u) => { for (let i = 0; i < 20; i++) {
            try { await window.live2dManager.loadModel(u, { isMobile: false }); return; }
            catch (e) { if (!/already loading/.test(String(e))) throw e; await new Promise(r => setTimeout(r, 500)); } } }""", url)
        pg.wait_for_function("!!(window.live2dManager.currentModel)", timeout=90000)
        pg.wait_for_timeout(3000)
        pg.evaluate(POSE)
    else:
        pg.evaluate(POSE.replace("document.body.style.background = '#ffffff';",
                                 "document.body.style.background = '#ffffff'; DemoVNMotion.begin(); "
                                 "DemoVNMotion.expression('neutral', {duration: 0}); "
                                 "DemoVNMotion.enter({from: 'right', shot: 'MS', duration: 0});"))
    pg.wait_for_timeout(1200)
    print('bounds', pg.evaluate(FIT))
    pg.wait_for_timeout(800)
    pg.screenshot(path=OUT)
    b.close()

# 裁掉空白、居中到 3:4 白底（三视图生成对参考图构图很敏感）
from PIL import Image  # noqa: E402
im = Image.open(OUT).convert('RGB')
box = Image.eval(im.convert('L'), lambda v: 255 if v < 245 else 0).getbbox()
if box:
    x0, y0, x1, y1 = box
    pad = 30
    c = im.crop((max(0, x0 - pad), max(0, y0 - pad), min(im.width, x1 + pad), min(im.height, y1 + pad)))
    W, H = c.size
    side = max(W * 4 // 3, H)
    bg = Image.new('RGB', (side * 3 // 4, side), (255, 255, 255))
    bg.paste(c, ((bg.width - W) // 2, (side - H) // 2))
    bg.resize((768, 1024)).save(OUT)
print(OUT)
