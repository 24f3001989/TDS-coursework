
const USERS = new Map([
    ["ff1b375f585a4e79ff6f30daf90c922e99f6e982d599d5b438ed5ab579dfcea3", "asha"],
    ["1f664eca103c6ccea9213f52142d6543f7fdd87d4db1050222792d035d7297d4", "kiran"]
]);

const NOTES = new Map([
    ["211", { owner: "asha", text: "NOTE-389AB4 asha note 2" }],
    ["233", { owner: "asha", text: "NOTE-389AB4 asha note 1" }],
    ["623", { owner: "asha", text: "NOTE-389AB4 asha note 3" }],
    ["788", { owner: "kiran", text: "NOTE-389AB4 kiran note 3" }],
    ["821", { owner: "kiran", text: "NOTE-389AB4 kiran note 1" }],
    ["839", { owner: "kiran", text: "NOTE-389AB4 kiran note 2" }]
]);

const APPROVED = "https://example.com/";

const json = (body, status = 200) =>
    Response.json(body, {
        status,
        headers: {
            "Cache-Control": "no-store"
        }
    });


async function authenticate(request) {
    const match = (request.headers.get("Authorization") ?? "")
        .match(/^Bearer +([^\s,]+)$/i);

    if (!match) return undefined;

    const bytes = new TextEncoder().encode(match[1]);
    const digest = await crypto.subtle.digest("SHA-256", bytes);

    const hash = Array.from(
        new Uint8Array(digest),
        b => b.toString(16).padStart(2, "0")
    ).join("");

    return USERS.get(hash);
}


export default {
    async fetch(request) {
        const user = await authenticate(request);

        if (!user) {
            return json({ error: "unauthorised" }, 401);
        }

        if (request.method !== "GET") {
            return json({ error: "method not allowed" }, 405);
        }

        const url = new URL(request.url);
        const match = url.pathname.match(/^\/notes\/([0-9]+)$/);

        // Note ownership validation
        if (match) {
            const note = NOTES.get(match[1]);

            if (!note || note.owner !== user) {
                return json({ error: "not found" }, 404);
            }

            return json({
                id: Number(match[1]),
                owner: note.owner,
                text: note.text
            });
        }

        // Strict URL allowlist
        if (url.pathname === "/preview") {
            const values = url.searchParams.getAll("url");

            if (values.length !== 1 || values[0] !== APPROVED) {
                return json({ error: "invalid url" }, 400);
            }

            try {
                const res = await fetch(APPROVED, {
                    redirect: "error"
                });

                return json({ status: res.status });

            } catch {
                return json({ error: "preview unavailable" }, 502);
            }
        }

        return json({ error: "not found" }, 404);
    }
};
