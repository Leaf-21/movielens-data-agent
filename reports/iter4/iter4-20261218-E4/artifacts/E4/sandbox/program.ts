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

const commonInput = {
  data_version: "movielens-1m-v2-clean-v1",
  profile_version: "profile-iter4-v1",
  split_id: "split-iter4-v1",
  t1: 974862386,
};

const results = [];

for (const genre of genres) {
  const result = await invokeTool("evaluate_pca_for_genre", {
    ...commonInput,
    genre,
  });

  results.push({
    genre,
    status: result.status,
    summary: result.summary,
    report_uri: result.report_uri,
    detail_uri: result.detail_uri,
  });
}

console.log(JSON.stringify(results, null, 2));
export default results;
