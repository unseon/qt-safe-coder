#include <QObject>
#include <vector>

int main()
{
    auto* parent = new QObject;
    auto* child = new QObject(parent);
    std::vector<QObject*> objects{child};
    objects.erase(objects.begin());
    delete parent;
    child->parent();
    return 0;
}
