const genres = ["Action"];
const baseParams = {
  data_version: "movielens-1m-v2-clean-v1",
  profile_version: "profile-iter4-v1",
  split_id: "split-iter4-v1",
  t1: 974862386,
};

const results = [];

for (const genre of genres) {
  const result = await invokeTool("evaluate_kmeans_for_genre", {
    genre,
    ...baseParams,
  });

  results.push({
    genre,
    status: result.status,
    summary: result.summary,
    report_uri: result.report_uri,
    detail_uri: result.detail_uri,
  });
}

const summary = results[0];

console.log(JSON.stringify(summary));
