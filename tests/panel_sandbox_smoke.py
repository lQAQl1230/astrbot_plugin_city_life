"""Optional offline browser checks. Run directly with Playwright and local Edge."""
from pathlib import Path

from playwright.sync_api import sync_playwright


PANEL = Path(__file__).resolve().parents[1] / "views" / "city_life_panel"
SHELL = """
<div id="tab-digital"><div id="bay" data-device="pc" data-pane="library"
 data-window="creator" data-mac-open="1">
 <header id="mac-menubar">访达</header>
 <div id="bay-body"><div id="desktop-bar">工坊</div>
  <section id="pc-desk"><div class="pc-screen">
   <section id="creator-app" class="creator-app"></section>
   <section id="draw-app" class="draw-app"></section>
  </div></section>
 </div>
 <nav id="bay-dock"><button><i></i>桌面</button></nav>
</div></div>
"""
FIXTURE = """
async () => {
  window.confirm = window.alert = undefined;
  window.posts = [];
  window.toasts = [];
  const project = {
    project_id:"demo", kind:"shortvideo", title:"散步", ratio:"9:16", status:"partial_ready",
    shots:[{index:1, duration_sec:5, image_file:"test.png", visual_prompt:"雨后"}],
    outputs:{has_video:false, bundle_ready:true}, review:{approved:false}, publish_copy:{tags:[]}
  };
  const state = {
    projects:[project], songs:[], ffmpeg_available:true, usage:{count:1},
    config:{default_image_backend:"cloud"}, video_usage:{count:0},
    video_config:{enabled:true, default_provider:"veo", send_keyframe_image:true},
    video_providers:[{id:"veo", cloud:true, ready:true}]
  };
  window.fetch = async (url, request) => {
    const path = new URL(url).pathname;
    let data;
    if (path.endsWith("/diagnose")) data = {server_id:"test"};
    else if (path.endsWith("/creator/state")) data = state;
    else if (path.endsWith("/draw/state")) data = {job:window.job};
    else if (path.endsWith("/creator/action") && request.method === "POST") {
      window.posts.push(JSON.parse(request.body));
      project.review.approved = true;
      data = project;
    } else throw Error("unexpected request");
    return new Response(JSON.stringify({ok:true,data}));
  };
  await window.cityLifeV2Lock(location.origin);
  await window.cityLifeCreator.open({character:()=>"pet"});
}
"""


def exercise(frame):
    dialog = frame.locator(".city-confirm[open]")
    delete = frame.locator('[data-op="delete_project"]')
    for cancel in ("Escape", "mask", "button"):
        delete.click()
        if cancel == "Escape":
            dialog.press("Escape")
        elif cancel == "mask":
            dialog.click(position={"x": 4, "y": 4})
        else:
            dialog.locator("[data-cancel]").click()
        dialog.wait_for(state="detached")
        assert frame.evaluate("posts.length") == 0

    for i, (action, message) in enumerate([
        ("reencode", "重新合成"), ("generate_shot_video", "Google Veo"),
        ("produce", "云端"), ("delete_project", "永久删除")
    ]):
        frame.locator(f'[data-op="{action}"]').click()
        assert message in dialog.inner_text()
        assert frame.evaluate("posts.length") == i
        dialog.locator("[data-accept]").click()
        posts = frame.evaluate("posts")
        assert len(posts) == i + 1 and posts[-1]["action"] == action
        assert posts[-1]["project_id"] == "demo" and posts[-1]["character_id"] == "pet"
        if action == "generate_shot_video":
            assert posts[-1]["provider"] == "veo" and posts[-1]["shot_index"] == 1

    frame.evaluate("""() => {
      HTMLDialogElement.prototype.showModal = undefined;
      window.cityLifeConfirm("<b>文本</b>").then(v=>window.approved=v);
    }""")
    assert dialog.locator("p").inner_text() == "<b>文本</b>"
    dialog.locator("[data-accept]").click()
    assert frame.evaluate("window.approved") is True

    frame.evaluate("""() => {
      document.querySelector("#bay").dataset.window = "draw";
      window.job = {status:"queued", job_id:"a"};
      window.cityLifeDraw.open({character:()=>"pet", toast:s=>toasts.push(s)});
    }""")
    for job_id, status in (("a", "done"), ("b", "failed")):
        for phase in ("running", status, status):
            frame.evaluate("""async job => {
              window.job = job;
              await window.cityLifeDraw.refresh();
            }""", dict(job_id=job_id, status=phase, work_id=job_id))
    toasts = frame.evaluate("toasts")
    assert len(toasts) == 2 and "已绘成" in toasts[0] and "未完成" in toasts[1]


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 880})
        page.set_default_timeout(10000)
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=SHELL)
                   if route.request.url == "https://panel.example/" else route.abort())
        errors = []
        page.on("pageerror", lambda error: errors.append(error.name))
        page.set_content('<iframe sandbox="allow-scripts allow-forms allow-downloads" '
                         'style="width:1200px;height:820px" src="https://panel.example/"></iframe>',
                         wait_until="domcontentloaded")
        frame = page.frames[1]
        frame.locator("#creator-app").wait_for(state="attached")
        for filename in ("style.css", "creator_theme.css", "draw_theme.css"):
            frame.add_style_tag(content=(PANEL / filename).read_text(encoding="utf-8"))
        for filename in ("api.js", "creator_ui.js", "draw_ui.js"):
            frame.add_script_tag(content=(PANEL / filename).read_text(encoding="utf-8"))
        frame.evaluate(FIXTURE)
        for width in (1200, 640):
            page.locator("iframe").evaluate("(el,w) => el.style.width=w+'px'", width)
            gap = frame.evaluate("""() => document.querySelector("#bay-dock").getBoundingClientRect().top
              - document.querySelector("#pc-desk").getBoundingClientRect().bottom""")
            assert gap >= 15, (width, gap)
            selects = frame.locator("#creator-app select")
            assert selects.count() >= 5
            assert selects.evaluate_all("""els=>els.every(el => el.offsetHeight===36 &&
              getComputedStyle(el).whiteSpace==="nowrap")""")
            print(f"Width {width}px, Dock gap {gap}px, {selects.count()} single-line selects")
        page.locator("iframe").evaluate("el => el.style.width='1200px'")
        exercise(frame)
        assert not errors, errors
        browser.close()
        print("Sandbox confirmations, cancellations, fallback and draw notifications passed")


if __name__ == "__main__":
    main()
