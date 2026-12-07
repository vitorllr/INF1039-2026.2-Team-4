(() => {
    const body = document.body;
    const openButton = document.querySelector("[data-nav-open]");
    const closeButtons = document.querySelectorAll("[data-nav-close]");
    const sidebar = document.querySelector(".sidebar");
    const scrim = document.querySelector(".nav-scrim");
    const mobileQuery = window.matchMedia("(max-width: 980px)");

    const syncNavigationAccessibility = (open) => {
        if (mobileQuery.matches) {
            sidebar?.toggleAttribute("inert", !open);
            sidebar?.setAttribute("aria-hidden", String(!open));
            scrim?.setAttribute("aria-hidden", String(!open));
            if (scrim) scrim.tabIndex = open ? 0 : -1;
        } else {
            sidebar?.removeAttribute("inert");
            sidebar?.removeAttribute("aria-hidden");
            scrim?.setAttribute("aria-hidden", "true");
            if (scrim) scrim.tabIndex = -1;
        }
    };

    const setMenu = (open) => {
        body.classList.toggle("nav-open", open);
        openButton?.setAttribute("aria-expanded", String(open));
        syncNavigationAccessibility(open);
        if (open) {
            document.querySelector(".sidebar-close")?.focus();
        }
    };

    openButton?.addEventListener("click", () => setMenu(true));
    closeButtons.forEach((button) => button.addEventListener("click", () => setMenu(false)));
    mobileQuery.addEventListener("change", () => setMenu(false));
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && body.classList.contains("nav-open")) {
            setMenu(false);
            openButton?.focus();
        }
    });

    const syncAlertFeed = () => {
        const feed = document.querySelector("[data-alert-feed]");
        if (!feed) return;
        const hidden = new Set(
            [...document.querySelectorAll("[data-alert-toggle]")]
                .filter((toggle) => toggle.getAttribute("aria-pressed") !== "true")
                .map((toggle) => toggle.dataset.alertToggle)
        );
        const cards = feed.querySelectorAll("[data-alert-category]");
        let visible = 0;
        cards.forEach((card) => {
            card.hidden = hidden.has(card.dataset.alertCategory);
            if (!card.hidden) visible += 1;
        });
        const empty = feed.querySelector("[data-alert-empty]");
        if (empty) empty.hidden = cards.length === 0 || visible > 0;
    };

    document.querySelectorAll("[data-toggle]").forEach((button) => {
        button.addEventListener("click", () => {
            const pressed = button.getAttribute("aria-pressed") === "true";
            button.setAttribute("aria-pressed", String(!pressed));
            syncAlertFeed();
        });
    });

    // Favoritar recarrega a página; guarda a rolagem para a pessoa continuar onde estava.
    const scrollKey = "bluetide:rolagem";
    const innerList = document.querySelector("[data-best-scroll]");
    document.querySelectorAll("form[action^='/favoritos/']").forEach((form) => {
        form.addEventListener("submit", () => {
            sessionStorage.setItem(scrollKey, JSON.stringify([location.href, window.scrollY, innerList?.scrollTop]));
        });
    });
    const [savedUrl, savedScroll, savedListScroll] = JSON.parse(sessionStorage.getItem(scrollKey) || "[]");
    sessionStorage.removeItem(scrollKey);
    if (savedUrl === location.href) {
        if (innerList) innerList.scrollTop = savedListScroll;
        window.scrollTo({ top: savedScroll, behavior: "instant" });
    }

    syncNavigationAccessibility(false);
})();
