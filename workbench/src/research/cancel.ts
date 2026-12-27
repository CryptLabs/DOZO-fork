import { writeJson } from "../write";
import { jobsPath, resource, submit, type Job } from "./api";
import { vlaRunsPath } from "./vlaApi";

export function cancelTraining(id: string, revision: string) {
  return submit<Job>(resource(jobsPath, id) + "/cancel", "train", {}, revision);
}

export function cancelVla(id: string, revision: string, registry: string) {
  return writeJson(resource(vlaRunsPath, id) + "/cancel", {
    action: "train", headers: {"X-Dozo-Config":revision, "X-Dozo-VLA-Config":registry}, body: {},
  });
}
