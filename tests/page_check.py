"""Opens the sample site at phone and desk widths, clicks every book, prints page width and errors, saves screenshots.
Usage: python tests/page_check.py <site folder> [screenshot folder]. Pass = no errors and page width equals screen width."""
import asyncio
from playwright.async_api import async_playwright
import os, sys
SITE = os.path.abspath(sys.argv[1]); OUT = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else ".")
URL = "file://" + SITE + "/index.html"
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        for name, scheme, w in [("p360_light", "light", 360), ("p400_dark", "dark", 400), ("desk_light", "light", 1100)]:
            ctx = await b.new_context(viewport={"width": w, "height": 900}, color_scheme=scheme, device_scale_factor=1)
            pg = await ctx.new_page(); errs = []
            pg.on("console", lambda m: errs.append(m.text) if m.type in ("error", "warning") else None)
            pg.on("pageerror", lambda e: errs.append("PAGEERR " + str(e)))
            await pg.goto(URL + "#charts"); await pg.wait_for_timeout(400)
            await pg.screenshot(path=OUT + f"/bk_{name}_charts_news.png")
            for label in ["Positioning", "EMA", "Breakout", "Bollinger", "Trend", "Carry"]:
                await pg.click("#booksC button:has-text('%s')" % label); await pg.wait_for_timeout(200)
                sw = await pg.evaluate("document.documentElement.scrollWidth")
                line = await pg.inner_text("#bookLine")
                pos = (await pg.inner_text("#position"))[:90].replace("\n", " | ")
                print(name, label, "scrollW", sw, "|", line[:70], "|", pos)
                if label in ("Positioning", "Bollinger", "Trend", "Carry"):
                    await pg.screenshot(path=OUT + f"/bk_{name}_charts_{label}.png", full_page=True)
            await pg.goto(URL + "#trades"); await pg.wait_for_timeout(300)
            await pg.click("#booksT button:has-text('Positioning')"); await pg.wait_for_timeout(200)
            await pg.screenshot(path=OUT + f"/bk_{name}_trades_pos.png", full_page=True)
            await pg.click("#booksT button:has-text('EMA')"); await pg.wait_for_timeout(200)
            await pg.screenshot(path=OUT + f"/bk_{name}_trades_ema.png", full_page=True)
            await pg.goto(URL + "#test"); await pg.wait_for_timeout(300)
            await pg.screenshot(path=OUT + f"/bk_{name}_test.png", full_page=True)
            print(name, "scrollW", await pg.evaluate("document.documentElement.scrollWidth"), "errors", [e for e in errs if "font" not in e.lower() and "ERR_" not in e][:5])
            await ctx.close()
        await b.close()
asyncio.run(main())
