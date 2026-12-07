// Avisa que a lista de melhores pontos continua abaixo do que está visível.
(() => {
    const frame = document.querySelector("[data-best-frame]");
    const list = frame?.querySelector("[data-best-scroll]");
    if (!list) return;
    const update = () => frame.classList.toggle("has-more", list.scrollHeight - list.clientHeight - list.scrollTop > 4);
    list.addEventListener("scroll", update, { passive: true });
    new ResizeObserver(update).observe(list);
})();

(() => {
    const frame = document.querySelector("[data-coast-map]");
    const svg = frame?.querySelector("[data-map-svg]");
    if (!frame || !svg) return;

    const ART_W = Number(frame.dataset.width);
    const ART_H = Number(frame.dataset.height);
    const MIN_VIEW_W = 180;
    const PIN_RADIUS = 13;
    const SVG_NS = "http://www.w3.org/2000/svg";
    const zoomInButton = frame.querySelector("[data-map-zoom-in]");
    const zoomOutButton = frame.querySelector("[data-map-zoom-out]");
    const clusterLayer = svg.querySelector("[data-map-clusters]");

    const pins = [...svg.querySelectorAll(".map-pin")].map((link) => ({
        link,
        x: Number(link.dataset.x),
        y: Number(link.dataset.y),
        region: link.dataset.region,
        posto: link.classList.contains("map-pin-posto"),
    }));
    const places = [...svg.querySelectorAll("[data-map-place]")].map((node) => {
        const [x, y] = node.getAttribute("transform").match(/-?[\d.]+/g).map(Number);
        return { node, x, y, text: node.textContent };
    });

    const view = { x: 0, y: 0, w: ART_W, h: ART_H };
    let box = { w: 1, h: 1 };
    let baseW = ART_W;
    let area = frame.dataset.area;
    let layoutScale = 0;

    const isSmall = () => window.matchMedia("(max-width: 680px)").matches;
    const clamp = (value, min, max) => Math.min(Math.max(value, min), max);
    const inArea = (pin) => area === "todos" || (area === "ipanema" ? pin.posto : pin.region === area);

    // Junta os pontos que ficariam um por cima do outro neste zoom.
    const group = (minDistance) => {
        const groups = pins.map((pin) => ({ x: pin.x, y: pin.y, members: [pin] }));
        for (;;) {
            let closest = null;
            for (let i = 0; i < groups.length; i += 1) {
                for (let j = i + 1; j < groups.length; j += 1) {
                    const distance = Math.hypot(groups[i].x - groups[j].x, groups[i].y - groups[j].y);
                    if (distance < minDistance && (!closest || distance < closest.distance)) closest = { i, j, distance };
                }
            }
            if (!closest) return groups;
            const [other] = groups.splice(closest.j, 1);
            const target = groups[closest.i];
            const total = target.members.length + other.members.length;
            target.x = (target.x * target.members.length + other.x * other.members.length) / total;
            target.y = (target.y * target.members.length + other.y * other.members.length) / total;
            target.members.push(...other.members);
        }
    };

    const createCluster = ({ x, y, members }, scale) => {
        const node = document.createElementNS(SVG_NS, "g");
        node.setAttribute("class", "map-cluster");
        node.setAttribute("role", "button");
        node.setAttribute("tabindex", "0");
        node.setAttribute("aria-label", `${members.length} pontos juntos nesta área. Aproximar`);
        node.setAttribute("transform", `translate(${x} ${y}) scale(${scale})`);
        node.innerHTML = `<circle class="map-pin-target" r="22"></circle><circle class="map-cluster-dot" r="15"></circle><text>${members.length}</text>`;
        const open = () => {
            fit(members);
            frame.focus({ preventScroll: true });
        };
        node.addEventListener("click", open);
        node.addEventListener("keydown", (event) => {
            if (event.key !== "Enter" && event.key !== " ") return;
            event.preventDefault();
            open();
        });
        return node;
    };

    const overlaps = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
    const rect = (x, y, width, height) => ({ left: x - width / 2, right: x + width / 2, top: y - height / 2, bottom: y + height / 2 });

    // Recalcula grupos e rótulos; só muda com o zoom, não com o arrasto.
    const layout = () => {
        const unitsPerPixel = view.w / box.w;
        const size = isSmall() ? 1 : 1.35;
        const scale = unitsPerPixel * size;
        const radius = PIN_RADIUS * scale;
        const groups = group(radius * 1.8);
        const taken = groups.map((g) => rect(g.x, g.y, radius * 2, radius * 2));

        clusterLayer.replaceChildren();
        groups.forEach((g) => {
            g.members.forEach((pin) => {
                pin.link.style.display = g.members.length > 1 ? "none" : "";
                pin.link.querySelector("g").setAttribute("transform", `translate(${pin.x} ${pin.y}) scale(${scale})`);
            });
            if (g.members.length > 1) clusterLayer.append(createCluster(g, scale));
        });

        groups
            .filter((g) => g.members.length === 1 && !g.members[0].posto)
            .forEach(({ members: [pin] }) => {
                const label = rect(pin.x, pin.y + 22 * scale, 44 * scale, 10 * scale);
                const free = !taken.some((other) => overlaps(label, other));
                pin.link.classList.toggle("is-unlabeled", !free);
                if (free) taken.push(label);
            });

        places.forEach(({ node, x, y, text }) => {
            const label = rect(x, y - 4 * unitsPerPixel, text.length * 9 * unitsPerPixel, 14 * unitsPerPixel);
            const free = !taken.some((other) => overlaps(label, other));
            node.style.display = free ? "" : "none";
            node.setAttribute("transform", `translate(${x} ${y}) scale(${unitsPerPixel})`);
            if (free) taken.push(label);
        });
        layoutScale = unitsPerPixel;
    };

    const apply = () => {
        view.x = clamp(view.x, 0, ART_W - view.w);
        view.y = clamp(view.y, 0, ART_H - view.h);
        svg.setAttribute("viewBox", `${view.x} ${view.y} ${view.w} ${view.h}`);
        if (Math.abs(view.w / box.w - layoutScale) > 1e-6) layout();
        zoomInButton.disabled = view.w <= MIN_VIEW_W + 1;
        zoomOutButton.disabled = view.w >= baseW - 1;
    };

    const setSize = (w) => {
        view.w = clamp(w, MIN_VIEW_W, baseW);
        view.h = view.w * (box.h / box.w);
    };

    const centerOn = (x, y) => {
        view.x = x - view.w / 2;
        view.y = y - view.h / 2;
        apply();
    };

    const zoomAt = (factor, px, py) => {
        const fx = view.x + (px / box.w) * view.w;
        const fy = view.y + (py / box.h) * view.h;
        setSize(view.w / factor);
        view.x = fx - (px / box.w) * view.w;
        view.y = fy - (py / box.h) * view.h;
        apply();
    };

    const fit = (targets) => {
        const xs = targets.map((p) => p.x);
        const ys = targets.map((p) => p.y);
        // As margens maiores evitam pontos escondidos atrás dos botões.
        const pad = isSmall() ? { left: 28, right: 28, top: 28, bottom: 84 } : { left: 100, right: 56, top: 48, bottom: 48 };
        const spanX = Math.max(...xs) - Math.min(...xs);
        const spanY = Math.max(...ys) - Math.min(...ys);
        setSize(Math.max((spanX * box.w) / (box.w - pad.left - pad.right), (spanY * box.w) / (box.h - pad.top - pad.bottom)));
        const unitsPerPixel = view.w / box.w;
        centerOn(
            (Math.min(...xs) + Math.max(...xs)) / 2 - ((pad.left - pad.right) / 2) * unitsPerPixel,
            (Math.min(...ys) + Math.max(...ys)) / 2 - ((pad.top - pad.bottom) / 2) * unitsPerPixel,
        );
    };

    const measure = () => {
        const bounds = svg.getBoundingClientRect();
        box = { w: bounds.width || 1, h: bounds.height || 1 };
        baseW = Math.min(ART_W, ART_H * (box.w / box.h));
    };

    const reset = () => {
        measure();
        layoutScale = 0;
        fit(pins.filter(inArea));
    };

    reset();
    new ResizeObserver(() => {
        const bounds = svg.getBoundingClientRect();
        if (bounds.width === box.w && bounds.height === box.h) return;
        const centerX = view.x + view.w / 2;
        const centerY = view.y + view.h / 2;
        const unitsPerPixel = view.w / box.w;
        measure();
        setSize(unitsPerPixel * box.w);
        layoutScale = 0;
        centerOn(centerX, centerY);
    }).observe(svg);

    const areaLinks = [...document.querySelectorAll("[data-map-areas] [data-area]")];
    const showActiveArea = () => {
        const strip = document.querySelector("[data-map-areas]");
        const active = strip.querySelector(".is-active");
        strip.scrollLeft = active.offsetLeft - strip.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2;
    };
    showActiveArea();
    areaLinks.forEach((link) => {
        link.addEventListener("click", (event) => {
            if (event.metaKey || event.ctrlKey || event.shiftKey) return;
            event.preventDefault();
            area = link.dataset.area;
            areaLinks.forEach((other) => {
                other.classList.toggle("is-active", other === link);
                other.toggleAttribute("aria-current", other === link);
            });
            document.querySelectorAll("[data-keeps-area]").forEach((keeper) => {
                const url = new URL(keeper.href);
                url.searchParams.set("regiao", area);
                keeper.href = url.href;
            });
            history.replaceState(null, "", link.href);
            // Os corações voltam para a tela atual, então precisam acompanhar a região escolhida.
            const here = location.pathname + location.search;
            document.querySelectorAll(".favorite-form input[name='next']").forEach((input) => {
                input.value = here;
            });
            document.querySelectorAll("a.heart").forEach((heart) => {
                const url = new URL(heart.href);
                url.searchParams.set("next", here);
                heart.href = url.href;
            });
            showActiveArea();
            reset();
        });
    });

    pins.forEach((pin) => {
        pin.link.addEventListener("focus", () => {
            const outside = pin.x < view.x || pin.x > view.x + view.w || pin.y < view.y || pin.y > view.y + view.h;
            if (outside) centerOn(pin.x, pin.y);
        });
    });

    zoomInButton.addEventListener("click", () => zoomAt(1.6, box.w / 2, box.h / 2));
    zoomOutButton.addEventListener("click", () => zoomAt(1 / 1.6, box.w / 2, box.h / 2));
    frame.querySelector("[data-map-reset]").addEventListener("click", reset);

    svg.addEventListener(
        "wheel",
        (event) => {
            event.preventDefault();
            const bounds = svg.getBoundingClientRect();
            zoomAt(Math.exp(-event.deltaY * 0.0018), event.clientX - bounds.left, event.clientY - bounds.top);
        },
        { passive: false },
    );

    const pointers = new Map();
    let dragged = false;
    let startPinch = null;

    svg.addEventListener("pointerdown", (event) => {
        pointers.set(event.pointerId, { x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY });
        dragged = false;
        if (pointers.size === 2) {
            const [a, b] = [...pointers.values()];
            startPinch = { distance: Math.hypot(a.x - b.x, a.y - b.y) };
        }
    });

    svg.addEventListener("pointermove", (event) => {
        const pointer = pointers.get(event.pointerId);
        if (!pointer) return;
        const dx = event.clientX - pointer.x;
        const dy = event.clientY - pointer.y;
        if (!dragged && Math.hypot(event.clientX - pointer.startX, event.clientY - pointer.startY) < 6) return;
        if (!dragged) {
            dragged = true;
            frame.classList.add("is-dragging");
            svg.setPointerCapture(event.pointerId);
        }
        pointer.x = event.clientX;
        pointer.y = event.clientY;
        if (pointers.size === 2 && startPinch) {
            const [a, b] = [...pointers.values()];
            const distance = Math.hypot(a.x - b.x, a.y - b.y);
            const bounds = svg.getBoundingClientRect();
            zoomAt(distance / startPinch.distance, (a.x + b.x) / 2 - bounds.left, (a.y + b.y) / 2 - bounds.top);
            startPinch.distance = distance;
        } else if (pointers.size === 1) {
            view.x -= (dx / box.w) * view.w;
            view.y -= (dy / box.h) * view.h;
            apply();
        }
    });

    const endPointer = (event) => {
        pointers.delete(event.pointerId);
        startPinch = null;
        if (pointers.size === 0) frame.classList.remove("is-dragging");
    };
    svg.addEventListener("pointerup", endPointer);
    svg.addEventListener("pointercancel", endPointer);

    svg.addEventListener(
        "click",
        (event) => {
            if (dragged) {
                event.preventDefault();
                event.stopPropagation();
                dragged = false;
            }
        },
        true,
    );

    frame.addEventListener("keydown", (event) => {
        if (event.target !== frame) return;
        const step = view.w * 0.15;
        const keys = {
            ArrowLeft: () => ((view.x -= step), apply()),
            ArrowRight: () => ((view.x += step), apply()),
            ArrowUp: () => ((view.y -= step), apply()),
            ArrowDown: () => ((view.y += step), apply()),
            "+": () => zoomAt(1.6, box.w / 2, box.h / 2),
            "=": () => zoomAt(1.6, box.w / 2, box.h / 2),
            "-": () => zoomAt(1 / 1.6, box.w / 2, box.h / 2),
            0: reset,
        };
        if (keys[event.key]) {
            event.preventDefault();
            keys[event.key]();
        }
    });
})();
