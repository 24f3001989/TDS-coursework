export default {
    async fetch(request) {
        const url = new URL(request.url);

        const nums = (url.searchParams.get("nums") ?? "")
            .split(",")
            .filter(n => n.trim() !== "")
            .map(Number);

        const result = Math.floor(
            nums.reduce((sum, n) => sum + n * n, 0)
        );

        return Response.json(
            {
                code: "TDS-1203C0",
                sum_of_squares: result
            },
            {
                status: 200,
                headers: {
                    "Access-Control-Allow-Origin": "*"
                }
            }
        );
    }
};
