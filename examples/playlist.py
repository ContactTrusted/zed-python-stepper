def total_seconds(durations):
    total = 0
    for seconds in durations:
        total += seconds
    return total


tracks = [42, 18, 25]
print(total_seconds(tracks))
