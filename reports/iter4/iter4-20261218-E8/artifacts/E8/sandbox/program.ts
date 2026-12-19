const genres = [
  "Action",
  "Adventure",
  "Animation",
  "Comedy",
  "Crime",
  "Drama",
  "Horror",
  "Romance",
  "Sci-Fi",
  "Thriller",
];

const fixedParams = {
  data_version: "movielens-1m-v2-clean-v1",
  profile_version: "profile-iter4-v1",
  split_id: "split-iter4-v1",
  t1: 974862386,
};

async function main() {
  const rows = [];

  for (const genre of genres) {
    const result: any = await invokeTool("evaluate_kmeans_for_genre", {
      genre,
      ...fixedParams,
    });

    rows.push({
      genre,
      status: result.status,
      summary: result.summary,
      report_uri: result.report_uri,
      detail_uri: result.detail_uri,
    });
  }

  return rows;
}

const summary = await main();
console.log(JSON.stringify(summary));
