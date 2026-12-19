async function main() {
  const genres = ["Action"];
  const outputs = [];

  for (const genre of genres) {
    const result = await invokeTool("evaluate_pca_for_genre", {
      genre,
      data_version: "movielens-1m-v2-clean-v1",
      profile_version: "profile-iter4-v1",
      split_id: "split-iter4-v1",
      t1: 974862386
    });

    outputs.push({
      genre,
      status: result.status,
      report_uri: result.report_uri,
      detail_uri: result.detail_uri,
      summary: result.summary,
      error: result.status === "SUCCESS" ? null : result.error
    });
  }

  console.log(JSON.stringify(outputs[0]));
}

main();
